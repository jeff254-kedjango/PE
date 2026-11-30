"""M5.2 WS1 final security closure — the twin API's per-process limits are exact under concurrency.

The defect closed here: WindowLimit.allow() used to CHECK the limit and RECORD the event in two steps, and the
authentication path checked "is this client limited?" before the work and recorded the failure after it. Any number
of simultaneous requests could pass the check before one of them recorded anything.

These tests are deterministic: threads are lined up with barriers (never with sleeps), and the interleaving that
exposed the old code is FORCED — every caller is held at the point between "decide" and "count" until all of them
are there. The numbers asserted are exact, not "at most".

    A1  ordinary admission          limit 10, 100 simultaneous callers of one key  → exactly 10 admitted, 90 refused
    A2  authentication failures     limit 10, 100 simultaneous bad attempts        → exactly 10 × 401, 90 × 429, and
                                                                                     exactly 10 signature checks
    A3  successful authentication   60 valid attempts (50 of them simultaneous)    → all 200, nothing counted
    A4  authority unavailable       503, reservation released, nothing counted
    A5  expiry and memory           events and abandoned reservations are reclaimed; the key table never exceeds
                                    its bound; a full table is never a free pass
    A6  client isolation            one client's exhaustion does not touch another; the client cannot pick its key
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from PE.twin.api import auth as api_auth
from PE.twin.api import limits as api_limits
from PE.twin.api.session_authority import AuthorityUnavailable

from .api_support import Api, api, keys, mint  # noqa: F401
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401

WAIT = 60          # seconds a barrier may wait before the test FAILS (a broken barrier is an error, never a pass)


def run_together(n: int, fn) -> list:
    """Call fn(i) from n threads that all start at the same instant; return the n results in index order.
    An exception in any thread fails the test."""
    start, out, errors = threading.Barrier(n, timeout=WAIT), [None] * n, []

    def body(i):
        try:
            start.wait()
            out[i] = fn(i)
        except BaseException as exc:            # noqa: BLE001 — reported below, in the test's own thread
            errors.append(exc)
    threads = [threading.Thread(target=body, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=WAIT * 2)
    assert not errors, errors[:3]
    assert not any(t.is_alive() for t in threads), "a caller never returned"
    return out


class GateClock:
    """A clock that forces the worst interleaving. A limiter reads the clock when it starts an operation.

      * gate 1 — every racing thread is held at its FIRST reading until all `parties` are there: all of them have
        started before any of them decides;
      * gate 2 — a racing thread that reads the clock a SECOND time (a limiter that checks in one step and records
        in another reads it again before recording) is held until all `parties` are there too: every check has
        then been made before a single event is recorded. An atomic limiter reads the clock once and never meets
        gate 2; the check-then-record limiter of d55b59e admits all `parties` under this clock, every time.

    Threads that arrive after gate 1 has opened (the test's own thread) are never held."""

    def __init__(self, parties: int):
        self.gate1, self.gate2 = threading.Barrier(parties, timeout=WAIT), threading.Barrier(parties, timeout=WAIT)
        self.seen, self.now, self.open1 = threading.local(), 0.0, False

    def __call__(self) -> float:
        reads = getattr(self.seen, "reads", 0)
        if reads == 0 and not self.open1:
            self.seen.racer = True
            self.gate1.wait()
            self.open1 = True
        elif reads == 1 and getattr(self.seen, "racer", False):
            self.gate2.wait()
        self.seen.reads = reads + 1
        return self.now


# ---- A1: ordinary atomic admission ----------------------------------------------------------------------------------
def test_A1_one_hundred_simultaneous_callers_get_exactly_the_allowance():
    limit, callers = 10, 100
    w = api_limits.WindowLimit(limit, window_s=60, clock=GateClock(callers))
    admitted = run_together(callers, lambda i: w.allow("one-key"))
    assert admitted.count(True) == 10 and admitted.count(False) == 90
    assert w.stats()["events"] == 10 and w.stats()["pending"] == 0
    # nobody is admitted afterwards either, however often it is asked
    assert [w.allow("one-key") for _ in range(50)].count(True) == 0


def test_A1_repeated_rounds_never_admit_an_eleventh():
    for round_no in range(25):
        w = api_limits.WindowLimit(10, window_s=60, clock=GateClock(100))
        admitted = run_together(100, lambda i: w.allow("k"))
        assert (admitted.count(True), admitted.count(False)) == (10, 90), round_no


def test_A1_simultaneous_reservations_are_bounded_by_what_is_left():
    limit, callers = 10, 100
    w = api_limits.WindowLimit(limit, window_s=60, clock=GateClock(callers))
    got = run_together(callers, lambda i: w.reserve("one-key"))
    held = [r for r in got if r is not None]
    assert len(held) == 10 and got.count(None) == 90
    assert w.stats() == {**w.stats(), "events": 0, "pending": 10}
    assert w.reserve("one-key") is None and w.allow("one-key") is False and w.exceeded("one-key") is True
    for r in held[:4]:
        r.settle()                                                       # four of them were failures …
    for r in held[4:]:
        r.release()                                                      # … six were not
    assert w.stats() == {**w.stats(), "events": 4, "pending": 0}
    # exactly the six that were given back can be taken again — by simultaneous callers
    w2_clock = GateClock(40)
    w._clock = w2_clock
    again = run_together(40, lambda i: w.reserve("one-key"))
    assert len([r for r in again if r is not None]) == 6 and again.count(None) == 34


def test_a_reservation_ends_exactly_once_whatever_is_called_on_it():
    w = api_limits.WindowLimit(3, window_s=60, clock=lambda: 0.0)
    r = w.reserve("k")
    r.settle(); r.settle(); r.release()                                  # noqa: E702 — the first call wins
    assert w.stats()["events"] == 1 and w.stats()["pending"] == 0
    r = w.reserve("k")
    r.release(); r.settle(); r.release()                                 # noqa: E702
    assert w.stats()["events"] == 1 and w.stats()["pending"] == 0
    with w.reserve("k") as r:                                            # leaving the block releases …
        assert w.stats()["pending"] == 1
    assert w.stats()["pending"] == 0 and w.stats()["events"] == 1
    with pytest.raises(RuntimeError):
        with w.reserve("k"):                                             # … also when the block raises
            raise RuntimeError("a fault that is not an authentication failure")
    assert w.stats()["pending"] == 0 and w.stats()["events"] == 1
    with w.reserve("k") as r:
        r.settle()                                                       # … and never undoes a settlement
    assert w.stats()["events"] == 2 and w.stats()["pending"] == 0
    off = api_limits.WindowLimit(0)
    with off.reserve("k") as r:                                          # a limit that is switched off reserves nothing
        r.settle()
    assert off.stats()["events"] == 0 and all(off.allow("k") for _ in range(100))


# ---- A5: expiry and memory -------------------------------------------------------------------------------------------
def test_A5_events_and_abandoned_reservations_are_reclaimed():
    now = [0.0]
    w = api_limits.WindowLimit(3, window_s=60, reservation_ttl_s=120, clock=lambda: now[0])
    assert [w.allow("a") for _ in range(4)] == [True, True, True, False]
    now[0] = 59.999
    assert w.allow("a") is False
    now[0] = 60.0                                                        # the window has moved past all three
    assert w.allow("a") is True and w.stats()["events"] == 1
    now[0] = 200.0
    assert w.stats() == {**w.stats(), "keys": 0, "events": 0, "pending": 0}              # the key itself is gone
    # a reservation nobody ended (its caller died) holds capacity only until its time-to-live
    leaked = [w.reserve("b") for _ in range(3)]
    assert all(leaked) and w.reserve("b") is None
    now[0] = 319.999
    assert w.reserve("b") is None
    now[0] = 320.0
    fresh = w.reserve("b")
    assert fresh is not None and w.stats()["pending"] == 1
    fresh.release()
    assert w.stats() == {**w.stats(), "keys": 0, "pending": 0}
    # if such a caller settles after all, the failure is still counted — accounting is never lost
    leaked[0].settle()
    assert w.stats()["events"] == 1
    leaked[1].release()                                                  # … and a late release changes nothing
    assert w.stats()["events"] == 1 and w.stats()["pending"] == 0
    # a key with nothing in the window and nothing in flight is not kept
    for i in range(1000):
        with w.reserve(f"visitor-{i}"):
            pass
    assert w.stats()["keys"] == 1                                        # only "b", which still has its late failure


def test_A5_the_key_table_never_exceeds_its_bound_and_a_full_table_is_not_a_free_pass():
    now = [0.0]
    limit, max_keys = 3, 50
    w = api_limits.WindowLimit(limit, window_s=60, max_keys=max_keys, clock=lambda: now[0])
    for i in range(max_keys):
        assert w.allow(f"resident-{i}") is True                          # 50 live keys: the table is full
    assert len(w._events) == max_keys
    # 2 000 keys the table has no room for: they are NOT admitted without limit — together they get one allowance
    outcomes = []
    for i in range(2000):
        outcomes.append(w.allow(f"stranger-{i}"))
        assert len(w._events) <= max_keys
    assert outcomes.count(True) == limit and outcomes[:limit] == [True] * limit
    assert w.stats()["overflow_events"] == limit and w.stats()["overflow_admissions"] == 2000
    # reservations: the same — nothing is admitted beyond the shared allowance, by any route
    assert all(w.reserve(f"other-{i}") is None for i in range(500))
    assert all(w.exceeded(f"unknown-{i}") for i in range(10))
    assert len(w._events) == max_keys
    # the keys that have their own bucket keep their own limit, exactly
    assert [w.allow("resident-7") for _ in range(4)] == [True, True, False, False]
    assert [w.allow("resident-8") for _ in range(4)] == [True, True, False, False]
    # when the window has moved on, the table is usable again and the overflow is empty
    now[0] = 60.0
    assert w.allow("stranger-0") is True and w.stats()["keys"] == 1 and w.stats()["overflow_events"] == 0


def test_A5_a_full_table_holds_under_simultaneous_strangers():
    limit, max_keys, callers = 10, 20, 100
    clock = GateClock(callers)
    w = api_limits.WindowLimit(limit, window_s=60, max_keys=max_keys, clock=lambda: 0.0)
    for i in range(max_keys):
        assert w.allow(f"resident-{i}")
    w._clock = clock
    got = run_together(callers, lambda i: w.reserve(f"stranger-{i}"))     # 100 different new keys at once
    assert len([r for r in got if r is not None]) == limit and got.count(None) == callers - limit
    assert len(w._events) == max_keys
    for r in got:
        if r is not None:
            r.settle()
    assert w.stats()["overflow_events"] == limit and w.reserve("one-more-stranger") is None


def test_an_ipv6_client_cannot_mint_keys_from_its_own_prefix():
    k = api_limits.limit_key
    assert k("203.0.113.9") == "203.0.113.9"
    assert k("2001:db8:1:2::1") == k("2001:db8:1:2:ffff:ffff:ffff:ffff") == "2001:db8:1:2::/64"
    assert k("2001:db8:1:3::1") != k("2001:db8:1:2::1")
    assert k("::ffff:203.0.113.9") == "203.0.113.9"                      # an IPv4-mapped address is that IPv4 client
    assert k("testclient") == "testclient"
    w = api_limits.WindowLimit(3, clock=lambda: 0.0)
    took = [w.allow(k(f"2001:db8:1:2::{i:x}")) for i in range(1, 500)]    # 499 addresses of one /64
    assert took.count(True) == 3 and w.stats()["keys"] == 1


# ---- the API: authentication ----------------------------------------------------------------------------------------
def _app(ops, keys, **env):                                              # noqa: F811
    a = Api(ops, keys, env=env)
    a.client.close()
    a.client = TestClient(a.app, client=("203.0.113.9", 50000))
    return a


def _get(a, headers, peer="203.0.113.9"):
    """One request from `peer` with a client of its own (a TestClient is not shared between threads)."""
    with TestClient(a.app, client=(peer, 50000)) as c:
        return c.get("/v1/me", headers=headers).status_code


def test_A2_one_hundred_simultaneous_bad_attempts_reach_exactly_ten_failures(ops, keys, monkeypatch):      # noqa: F811
    limit, attempts = 10, 100
    a = _app(ops, keys, TWIN_API_AUTH_FAILURES_PER_MINUTE=str(limit))
    try:
        bad = {"Authorization": "Bearer " + mint(keys, key=keys["foreign_private"])}       # signed by another key
        real_decode, calls, lock = api_auth.jwt.decode, [], threading.Lock()
        together = threading.Barrier(limit, timeout=WAIT)

        def decode(*args, **kw):
            with lock:
                calls.append(threading.get_ident())
            together.wait()                    # the admitted attempts are IN FLIGHT together: the check is long over
            return real_decode(*args, **kw)
        monkeypatch.setattr(api_auth.jwt, "decode", decode)
        codes = run_together(attempts, lambda i: _get(a, bad))
        assert (codes.count(401), codes.count(429)) == (10, 90) and len(codes) == 100
        assert len(calls) == 10                                          # not one signature check beyond the limit
        assert a.authority.calls == 0
        stats = a.app.state.auth_failures.stats()
        assert (stats["events"], stats["pending"], stats["keys"]) == (10, 0, 1)
        # and the client stays cut off: a VALID token is answered 429 before any work
        monkeypatch.setattr(api_auth.jwt, "decode", real_decode)
        assert _get(a, a.staff()) == 429 and a.authority.calls == 0
    finally:
        a.close()


def test_A2_revoked_sessions_are_counted_and_no_excess_attempt_reaches_the_authority(ops, keys):          # noqa: F811
    """A correctly signed token of a session that is no longer in force: an authentication failure by policy.
    Here the expensive step is the session authority — it is asked exactly `limit` times."""
    limit, attempts = 10, 100
    a = _app(ops, keys, TWIN_API_AUTH_FAILURES_PER_MINUTE=str(limit))
    try:
        revoked = {"Authorization": "Bearer " + mint(keys, sid="a-session-that-was-revoked")}
        real, together = a.authority.introspect, threading.Barrier(limit, timeout=WAIT)

        def introspect(token, payload):
            together.wait()
            return real(token, payload)
        a.authority.introspect = introspect
        codes = run_together(attempts, lambda i: _get(a, revoked))
        assert (codes.count(401), codes.count(429)) == (10, 90)
        assert a.authority.calls == 10
        assert a.app.state.auth_failures.stats()["events"] == 10
    finally:
        a.close()


def test_missing_and_malformed_credentials_are_counted_failures_too(ops, keys):                             # noqa: F811
    a = _app(ops, keys, TWIN_API_AUTH_FAILURES_PER_MINUTE="4")
    try:
        assert [_get(a, {}), _get(a, {"Authorization": "Bearer nonsense"}), _get(a, {"Authorization": "Basic eA=="}),
                _get(a, {"Authorization": "Bearer " + mint(keys, ttl_s=-5)})] == [401, 401, 401, 401]
        assert a.app.state.auth_failures.stats()["events"] == 4
        assert _get(a, a.staff()) == 429
    finally:
        a.close()


def test_A3_sixty_valid_authentications_fifty_of_them_simultaneous_count_nothing(ops, keys):               # noqa: F811
    limit, batch = 200, 50
    a = _app(ops, keys, TWIN_API_AUTH_FAILURES_PER_MINUTE=str(limit))
    try:
        good = a.staff()
        assert [_get(a, good) for _ in range(10)] == [200] * 10                           # ten, one after another
        assert a.app.state.auth_failures.stats() == {**a.app.state.auth_failures.stats(), "keys": 0, "events": 0, "pending": 0}
        real, together, seen = a.authority.introspect, threading.Barrier(batch, timeout=WAIT), []

        def introspect(token, payload):
            together.wait()                    # all fifty are in flight, each holding a reservation …
            seen.append(a.app.state.auth_failures.stats()["pending"])
            return real(token, payload)
        a.authority.introspect = introspect
        codes = run_together(batch, lambda i: _get(a, good))
        assert codes == [200] * 50
        assert max(seen) <= 50 and seen[0] >= 1                           # … which were really held while in flight
        stats = a.app.state.auth_failures.stats()
        assert (stats["keys"], stats["events"], stats["pending"]) == (0, 0, 0)            # … and all given back
        # nothing was counted: the whole allowance is still there for real failures
        a.authority.introspect = real
        bad = {"Authorization": "Bearer nonsense"}
        assert [_get(a, bad) for _ in range(limit)] == [401] * limit and _get(a, bad) == 429
    finally:
        a.close()


def test_attempts_in_flight_use_the_allowance_until_they_are_decided(ops, keys):                           # noqa: F811
    """The documented consequence of exactness: with a limit of 5, five attempts under way are the most there can
    be; a sixth simultaneous request is answered 429 — and is served as soon as the others are decided."""
    a = _app(ops, keys, TWIN_API_AUTH_FAILURES_PER_MINUTE="5")
    try:
        good, real = a.staff(), a.authority.introspect
        inside, go = threading.Barrier(6, timeout=WAIT), threading.Event()

        def introspect(token, payload):
            inside.wait()                                                # five requests + the test's own thread
            assert go.wait(WAIT)
            return real(token, payload)
        a.authority.introspect = introspect
        results = []
        threads = [threading.Thread(target=lambda: results.append(_get(a, good)), daemon=True) for _ in range(5)]
        for t in threads:
            t.start()
        inside.wait()                                                    # all five are held inside the authority call
        assert a.app.state.auth_failures.stats()["pending"] == 5
        calls = a.authority.calls
        assert _get(a, good) == 429 and a.authority.calls == calls       # the sixth: refused, the authority not asked
        go.set()
        for t in threads:
            t.join(timeout=WAIT)
        assert results == [200] * 5
        a.authority.introspect = real
        assert a.app.state.auth_failures.stats()["pending"] == 0 and _get(a, good) == 200
    finally:
        a.close()


def test_A4_an_unavailable_authority_is_a_503_that_releases_its_reservation_and_counts_nothing(ops, keys):  # noqa: F811
    limit = 3
    a = _app(ops, keys, TWIN_API_AUTH_FAILURES_PER_MINUTE=str(limit))
    try:
        good = a.staff()
        a.authority.down = True
        for _ in range(20):                                              # far more than the limit, one after another
            assert _get(a, good) == 503
            stats = a.app.state.auth_failures.stats()
            assert (stats["keys"], stats["events"], stats["pending"]) == (0, 0, 0)
        # … and simultaneously: three in flight at once, each a 503, each released
        real, together = a.authority.introspect, threading.Barrier(limit, timeout=WAIT)

        def introspect(token, payload):
            together.wait()
            return real(token, payload)
        a.authority.introspect = introspect
        assert run_together(limit, lambda i: _get(a, good)) == [503] * limit
        a.authority.introspect = real
        stats = a.app.state.auth_failures.stats()
        assert (stats["keys"], stats["events"], stats["pending"]) == (0, 0, 0)
        # the outage cost the client nothing: it is served at once when the authority is back, and it still has
        # its whole allowance of real failures
        a.authority.down = False
        assert _get(a, good) == 200
        bad = {"Authorization": "Bearer nonsense"}
        assert [_get(a, bad) for _ in range(limit + 1)] == [401, 401, 401, 429]

        # a fault inside authentication (not an AuthorityUnavailable) is a 500 — and releases as well
        def broken(token, payload):
            raise RuntimeError("fault injected by the test")
        other = "198.51.100.77"
        a.authority.introspect = broken
        with TestClient(a.app, client=(other, 50000), raise_server_exceptions=False) as c:
            assert c.get("/v1/me", headers=good).status_code == 500
        a.authority.introspect = real
        assert a.app.state.auth_failures.exceeded(api_limits.limit_key(other)) is False
        assert _get(a, good, peer=other) == 200
        assert a.app.state.auth_failures.stats()["pending"] == 0

        # the client's own exception type is what the 503 path rests on
        def away(token, payload):
            raise AuthorityUnavailable("test")
        a.authority.introspect = away
        assert _get(a, good, peer=other) == 503 and a.app.state.auth_failures.stats()["pending"] == 0
    finally:
        a.close()


def test_A6_one_clients_exhaustion_leaves_the_others_alone_and_nobody_picks_its_own_key(ops, keys):        # noqa: F811
    a = _app(ops, keys, TWIN_API_AUTH_FAILURES_PER_MINUTE="3", TWIN_API_TRUSTED_PROXIES="127.0.0.1")
    try:
        good, bad = a.staff(), {"Authorization": "Bearer nonsense"}
        via = lambda fwd, h: _get(a, {**h, "X-Forwarded-For": fwd}, peer="127.0.0.1")     # noqa: E731 — through the gateway
        # client A, simultaneously: 30 bad attempts → exactly 3 failures
        codes = run_together(30, lambda i: via("198.51.100.7", bad))
        assert (codes.count(401), codes.count(429)) == (3, 27)
        assert via("198.51.100.7", good) == 429
        # client B is untouched, and so is a direct client
        assert via("198.51.100.8", good) == 200 and _get(a, good, peer="203.0.113.50") == 200
        # A cannot become somebody else by prepending addresses: the right-most untrusted hop is its key
        assert via("8.8.8.8, 198.51.100.7", good) == 429 and via("198.51.100.8, 198.51.100.7", good) == 429
        # a forwarded header from a peer that is NOT a trusted proxy is ignored: that peer is the client
        direct = "203.0.113.60"
        assert [_get(a, {**bad, "X-Forwarded-For": f"10.9.9.{i}"}, peer=direct) for i in range(5)] == [401, 401, 401, 429, 429]
        assert _get(a, {**good, "X-Forwarded-For": "198.51.100.8"}, peer=direct) == 429
        # the gateway's own address is never a key: requests without a usable forwarded address are not limited here
        assert [_get(a, bad, peer="127.0.0.1") for _ in range(8)] == [401] * 8
        # an IPv6 client is limited by its /64, whatever address of it is used
        v6 = [via(f"2001:db8:5:6::{i:x}", bad) for i in range(1, 7)]
        assert v6 == [401, 401, 401, 429, 429, 429] and via("2001:db8:5:7::1", good) == 200
        stats = a.app.state.auth_failures.stats()
        assert stats["pending"] == 0 and stats["keys"] == 3              # A, the direct client, the IPv6 /64
    finally:
        a.close()


def test_decisions_per_reviewer_are_admitted_atomically(ops, keys):                                        # noqa: F811
    """The decision limit uses the same atomic admission (allow): 40 simultaneous askers, limit 6 → exactly 6."""
    a = _app(ops, keys, TWIN_API_DECISIONS_PER_MINUTE="6")
    try:
        limiter = a.app.state.decisions
        limiter._clock = GateClock(40)
        got = run_together(40, lambda i: limiter.allow("weespas-user-0042"))
        assert (got.count(True), got.count(False)) == (6, 34)
        assert limiter.allow("weespas-admin-0001") is True               # another reviewer has their own allowance
    finally:
        a.close()
