"""One-time-code service: the security contract, exercised against a REAL Redis.

These tests are about outcomes an attacker cares about, not about how the module
is written: can a code be read from storage, replayed, brute-forced, kept alive by
asking for a new one, or attacked from a second worker that doesn't share state?

Runs the production Lua scripts (see conftest.auth_redis_url). No SMS is sent.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from redis import Redis

from PE.weespas.core.config import Settings, settings
from PE.weespas.services import otp_service, sms_service
from PE.weespas.services.otp_service import (
    OtpRateLimited, OtpUnavailable, VerifyOutcome,
    PURPOSE_LOGIN, PURPOSE_REGISTER, PURPOSE_PHONE_CHANGE,
)
from tests.auth_helpers import all_redis_text, unique_phone

_WEESPAS_DIR = Path(__file__).resolve().parents[1]


def _wrong(code: str) -> str:
    """A 6-digit code guaranteed to differ from `code`."""
    return f"{(int(code) + 1) % 1_000_000:06d}"


# ── generation ────────────────────────────────────────────────────────────────

def test_code_is_six_digits_from_the_csprng(monkeypatch):
    calls = []
    real = otp_service.secrets.randbelow

    def spy(n):
        calls.append(n)
        return real(n)

    monkeypatch.setattr(otp_service.secrets, "randbelow", spy)
    code = otp_service.generate_code()
    assert len(code) == 6 and code.isdigit()
    assert calls == [1_000_000]          # drawn from `secrets`, over the full space


def test_leading_zeros_are_preserved(monkeypatch):
    monkeypatch.setattr(otp_service.secrets, "randbelow", lambda n: 42)
    assert otp_service.generate_code() == "000042"


def test_no_auth_module_uses_the_non_cryptographic_random_module():
    for rel in ("services/otp_service.py", "services/auth_service.py", "routers/me.py",
                "routers/auth.py"):
        source = (_WEESPAS_DIR / rel).read_text()
        assert "import random" not in source, rel
        assert "random.choices" not in source, rel


# ── storage: nothing recoverable at rest ──────────────────────────────────────

def test_stored_state_contains_neither_the_code_nor_the_phone(auth_redis):
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    dump = all_redis_text(auth_redis)
    assert dump, "expected the issue to have written state"
    assert code not in dump
    assert phone not in dump and phone.lstrip("+") not in dump


def test_stored_hash_is_keyed_by_the_server_secret(auth_redis, monkeypatch):
    """Same code, same phone, different server secret → different stored value. So a
    Redis dump without the secret cannot be brute-forced over the 10^6 code space."""
    phone = unique_phone()
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    monkeypatch.setattr(otp_service, "generate_code", lambda: "123456")

    otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    first = auth_redis.get(otp_service._code_key(PURPOSE_LOGIN, phone))

    monkeypatch.setattr(settings, "secret_key", "a-different-server-secret")
    otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    second = auth_redis.get(otp_service._code_key(PURPOSE_LOGIN, phone))

    assert first and second and first != second
    assert "123456" not in first and "123456" not in second


# ── verify: expiry, single use, isolation ─────────────────────────────────────

def test_correct_code_verifies_once_and_cannot_be_replayed(auth_redis):
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    assert otp_service.verify_code(PURPOSE_LOGIN, phone, code).ok
    replay = otp_service.verify_code(PURPOSE_LOGIN, phone, code)
    assert replay.outcome is VerifyOutcome.INVALID


def test_expired_code_is_rejected(auth_redis, monkeypatch):
    monkeypatch.setattr(settings, "otp_ttl_s", 1)
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    time.sleep(1.3)
    assert otp_service.verify_code(PURPOSE_LOGIN, phone, code).outcome is VerifyOutcome.INVALID


def test_a_new_code_invalidates_the_previous_one(auth_redis, monkeypatch):
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    phone = unique_phone()
    codes = iter(["111111", "222222"])
    monkeypatch.setattr(otp_service, "generate_code", lambda: next(codes))
    old = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    new = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    assert otp_service.verify_code(PURPOSE_LOGIN, phone, old).outcome is VerifyOutcome.INVALID
    assert otp_service.verify_code(PURPOSE_LOGIN, phone, new).ok


def test_code_is_bound_to_its_purpose(auth_redis):
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    assert otp_service.verify_code(PURPOSE_REGISTER, phone, code).outcome is VerifyOutcome.INVALID
    # …and the cross-purpose attempt did not consume the real code.
    assert otp_service.verify_code(PURPOSE_LOGIN, phone, code).ok


def test_code_is_bound_to_its_subject(auth_redis):
    alice, bob = unique_phone(), unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, alice, alice)
    assert otp_service.verify_code(PURPOSE_LOGIN, bob, code).outcome is VerifyOutcome.INVALID


def test_code_is_bound_to_the_target_it_authorises(auth_redis):
    """A phone-change code texted for number A must not confirm number B."""
    subject = "user:abc"
    a, b = unique_phone(), unique_phone()
    code = otp_service.issue_code(PURPOSE_PHONE_CHANGE, subject, a, binding=a)
    assert otp_service.verify_code(
        PURPOSE_PHONE_CHANGE, subject, code, binding=b).outcome is VerifyOutcome.INVALID
    assert otp_service.verify_code(PURPOSE_PHONE_CHANGE, subject, code, binding=a).ok


# ── attempt limiting ──────────────────────────────────────────────────────────

def test_repeated_wrong_codes_lock_and_destroy_the_real_code(auth_redis):
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    outcomes = [otp_service.verify_code(PURPOSE_LOGIN, phone, _wrong(code))
                for _ in range(settings.otp_max_failures)]
    assert [o.outcome for o in outcomes[:-1]] == [VerifyOutcome.INVALID] * 4
    assert [o.remaining_attempts for o in outcomes[:-1]] == [4, 3, 2, 1]
    assert outcomes[-1].outcome is VerifyOutcome.LOCKED
    assert 0 < outcomes[-1].retry_after <= settings.otp_failure_window_s

    # The RIGHT code no longer works: it was destroyed, not merely hidden.
    locked = otp_service.verify_code(PURPOSE_LOGIN, phone, code)
    assert locked.outcome is VerifyOutcome.LOCKED
    assert auth_redis.get(otp_service._code_key(PURPOSE_LOGIN, phone)) is None


def test_requesting_a_new_code_does_not_reset_the_failure_count(auth_redis, monkeypatch):
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    for _ in range(3):
        assert otp_service.verify_code(
            PURPOSE_LOGIN, phone, _wrong(code)).outcome is VerifyOutcome.INVALID

    fresh = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)   # attacker asks again
    assert otp_service.verify_code(
        PURPOSE_LOGIN, phone, _wrong(fresh)).outcome is VerifyOutcome.INVALID      # 4th
    assert otp_service.verify_code(
        PURPOSE_LOGIN, phone, _wrong(fresh)).outcome is VerifyOutcome.LOCKED       # 5th
    assert otp_service.verify_code(PURPOSE_LOGIN, phone, fresh).outcome is VerifyOutcome.LOCKED


def test_no_new_code_can_be_requested_while_locked(auth_redis, monkeypatch):
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    for _ in range(settings.otp_max_failures):
        otp_service.verify_code(PURPOSE_LOGIN, phone, _wrong(code))
    with pytest.raises(OtpRateLimited) as exc:
        otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    assert exc.value.reason == "locked"
    assert exc.value.retry_after > 0


def test_switching_purpose_does_not_buy_a_second_guess_budget(auth_redis, monkeypatch):
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    phone = unique_phone()
    login = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    for _ in range(settings.otp_max_failures):
        otp_service.verify_code(PURPOSE_LOGIN, phone, _wrong(login))
    assert otp_service.verify_code(
        PURPOSE_REGISTER, phone, "000000").outcome is VerifyOutcome.LOCKED


def test_guessing_with_no_active_code_still_spends_attempts(auth_redis):
    phone = unique_phone()
    outcomes = [otp_service.verify_code(PURPOSE_LOGIN, phone, "123456").outcome
                for _ in range(settings.otp_max_failures)]
    assert outcomes[-1] is VerifyOutcome.LOCKED


def test_success_clears_the_failure_count(auth_redis, monkeypatch):
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    for _ in range(3):
        otp_service.verify_code(PURPOSE_LOGIN, phone, _wrong(code))
    assert otp_service.verify_code(PURPOSE_LOGIN, phone, code).ok
    again = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    first_miss = otp_service.verify_code(PURPOSE_LOGIN, phone, _wrong(again))
    assert first_miss.outcome is VerifyOutcome.INVALID and first_miss.remaining_attempts == 4


def test_a_successful_contact_change_does_not_wipe_the_failure_count(auth_redis, monkeypatch):
    """A signed-in user guessing the code for a number they don't own must not be able
    to reset their count by confirming a change to something they DO own."""
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    subject, target, own = "user:42", unique_phone(), unique_phone()
    code = otp_service.issue_code(PURPOSE_PHONE_CHANGE, subject, target, binding=target)
    for _ in range(3):
        otp_service.verify_code(PURPOSE_PHONE_CHANGE, subject, _wrong(code), binding=target)

    mine = otp_service.issue_code(PURPOSE_PHONE_CHANGE, subject, own, binding=own)
    assert otp_service.verify_code(PURPOSE_PHONE_CHANGE, subject, mine, binding=own).ok

    again = otp_service.issue_code(PURPOSE_PHONE_CHANGE, subject, target, binding=target)
    miss = otp_service.verify_code(PURPOSE_PHONE_CHANGE, subject, _wrong(again), binding=target)
    assert miss.outcome is VerifyOutcome.INVALID and miss.remaining_attempts == 1   # 4th, not 1st
    assert otp_service.verify_code(
        PURPOSE_PHONE_CHANGE, subject, _wrong(again), binding=target).outcome is VerifyOutcome.LOCKED


def test_lock_lifts_when_the_window_expires(auth_redis, monkeypatch):
    monkeypatch.setattr(settings, "otp_failure_window_s", 1)
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    for _ in range(settings.otp_max_failures):
        otp_service.verify_code(PURPOSE_LOGIN, phone, _wrong(code))
    time.sleep(1.3)
    fresh = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    assert otp_service.verify_code(PURPOSE_LOGIN, phone, fresh).ok


# ── send limiting ─────────────────────────────────────────────────────────────

def test_resend_cooldown_per_destination(auth_redis):
    phone = unique_phone()
    otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    with pytest.raises(OtpRateLimited) as exc:
        otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    assert exc.value.reason == "cooldown"
    assert 0 < exc.value.retry_after <= settings.otp_send_cooldown_s


def test_a_refused_request_leaves_the_existing_code_usable(auth_redis):
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    with pytest.raises(OtpRateLimited):
        otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    assert otp_service.verify_code(PURPOSE_LOGIN, phone, code).ok


def test_max_sends_per_window_per_destination(auth_redis, monkeypatch):
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    phone = unique_phone()
    for _ in range(settings.otp_send_max):
        otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    with pytest.raises(OtpRateLimited) as exc:
        otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    assert exc.value.reason == "send_limit"
    # A different purpose to the SAME phone is the same destination → still refused.
    with pytest.raises(OtpRateLimited):
        otp_service.issue_code(PURPOSE_REGISTER, phone, phone)
    # Another phone is unaffected.
    other = unique_phone()
    assert otp_service.issue_code(PURPOSE_LOGIN, other, other)


def test_per_ip_budget_spans_many_phones(auth_redis, monkeypatch):
    monkeypatch.setattr(settings, "otp_ip_send_max", 3)
    ip = "203.0.113.77"
    for _ in range(3):
        p = unique_phone()
        otp_service.issue_code(PURPOSE_LOGIN, p, p, client_ip=ip)
    with pytest.raises(OtpRateLimited) as exc:
        p = unique_phone()
        otp_service.issue_code(PURPOSE_LOGIN, p, p, client_ip=ip)
    assert exc.value.reason == "ip_limit"
    # No code was stored for the refused phone.
    assert auth_redis.get(otp_service._code_key(PURPOSE_LOGIN, p)) is None


# ── client address used for limiting ──────────────────────────────────────────
# (Public addresses below: documentation ranges like 203.0.113.0/24 are "not globally
# routable" to Python's ipaddress and would be treated like a private proxy.)

def _req(peer: str | None, xff: str | None = None):
    headers = {"x-forwarded-for": xff} if xff else {}
    client = SimpleNamespace(host=peer) if peer is not None else None
    return SimpleNamespace(client=client, headers=headers)


def test_forwarded_header_is_ignored_without_a_trusted_proxy(auth_redis):
    # hops=0 (default): a client-supplied X-Forwarded-For must not choose the key.
    assert otp_service.client_ip(_req("41.90.64.10", "8.8.8.8")) == "41.90.64.10"


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1", "10.0.0.5", "172.17.0.1", "192.168.1.1",
                                  "169.254.1.1", "testclient", "", None])
def test_a_proxy_or_container_address_is_never_used_as_the_client(auth_redis, peer):
    """Behind an undeclared proxy every request carries the proxy's address. Keying on
    it would put all visitors in ONE bucket — one abuser could then exhaust the budget
    for the whole site — so such addresses yield no key at all."""
    assert otp_service.client_ip(_req(peer, "8.8.8.8")) is None


def test_trusted_proxy_takes_the_rightmost_hop_not_the_spoofable_first(auth_redis, monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    # Client sent "X-Forwarded-For: 9.9.9.9"; our nginx appended the real peer.
    assert otp_service.client_ip(_req("127.0.0.1", "9.9.9.9, 41.90.64.23")) == "41.90.64.23"
    # Two proxies: the client is the second entry from the right.
    monkeypatch.setattr(settings, "trusted_proxy_hops", 2)
    assert otp_service.client_ip(_req("127.0.0.1", "9.9.9.9, 41.90.64.23, 10.0.0.2")) == "41.90.64.23"


def test_missing_forwarded_header_falls_back_to_the_peer_not_to_no_limit(auth_redis, monkeypatch):
    """The app was reached directly, bypassing the declared proxy: the limit must still
    apply (keyed on the real peer), not silently switch off."""
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    assert otp_service.client_ip(_req("41.90.64.99", None)) == "41.90.64.99"
    assert otp_service.client_ip(_req("127.0.0.1", None)) is None


def test_per_ip_attempt_budget(auth_redis, monkeypatch):
    monkeypatch.setattr(settings, "auth_ip_attempt_max", 3)
    for _ in range(3):
        otp_service.spend_ip_attempt("41.90.64.10")
    with pytest.raises(OtpRateLimited) as exc:
        otp_service.spend_ip_attempt("41.90.64.10")
    assert exc.value.reason == "ip_limit" and exc.value.retry_after > 0
    otp_service.spend_ip_attempt("41.90.64.11")          # another client is unaffected
    otp_service.spend_ip_attempt(None)                    # unknown address: no-op, no error


# ── fail closed ───────────────────────────────────────────────────────────────

def test_redis_outage_refuses_to_issue_or_verify(tmp_path, monkeypatch):
    dead = Redis.from_url(f"unix://{tmp_path}/nothing-listens-here.sock",
                          decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
    monkeypatch.setattr(otp_service, "_client", dead)
    phone = unique_phone()
    with pytest.raises(OtpUnavailable):
        otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    with pytest.raises(OtpUnavailable):
        otp_service.verify_code(PURPOSE_LOGIN, phone, "123456")


# ── shared across workers / instances ─────────────────────────────────────────

def test_limits_hold_across_two_independent_connections(auth_redis, auth_redis_url, monkeypatch):
    """Two 'app instances' (two separate Redis connections, nothing shared in the
    Python process) see ONE failure count and ONE cooldown."""
    url, _ = auth_redis_url
    instance_a = Redis.from_url(url, decode_responses=True)
    instance_b = Redis.from_url(url, decode_responses=True)
    phone = unique_phone()
    try:
        monkeypatch.setattr(otp_service, "_client", instance_a)
        code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)

        monkeypatch.setattr(otp_service, "_client", instance_b)
        with pytest.raises(OtpRateLimited):                       # cooldown set via A
            otp_service.issue_code(PURPOSE_LOGIN, phone, phone)

        outcomes = []
        for i in range(settings.otp_max_failures):
            monkeypatch.setattr(otp_service, "_client", instance_a if i % 2 else instance_b)
            outcomes.append(otp_service.verify_code(PURPOSE_LOGIN, phone, _wrong(code)).outcome)
        assert outcomes[-1] is VerifyOutcome.LOCKED
        assert outcomes.count(VerifyOutcome.INVALID) == settings.otp_max_failures - 1

        monkeypatch.setattr(otp_service, "_client", instance_a)
        assert otp_service.verify_code(PURPOSE_LOGIN, phone, code).outcome is VerifyOutcome.LOCKED
    finally:
        instance_a.close()
        instance_b.close()


_WORKER = r"""
import json, os, sys
from PE.weespas.services import otp_service
phone, guesses = sys.argv[1], sys.argv[2:]
out = []
for g in guesses:
    r = otp_service.verify_code("login", phone, g)
    out.append(r.outcome.value)
print(json.dumps(out))
"""


def _spawn_worker(url: str, phone: str, guesses: list[str]) -> subprocess.Popen:
    env = dict(os.environ)
    env.update({
        "REDIS_URL": url,
        "SECRET_KEY": settings.secret_key,
        "DATABASE_URL": settings.database_url,     # imported, never queried, by the worker
        "PYTHONPATH": os.pathsep.join(sys.path),
    })
    return subprocess.Popen([sys.executable, "-c", _WORKER, phone, *guesses],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_attempt_limit_holds_across_separate_worker_processes(auth_redis, auth_redis_url):
    """Four OS processes (each its own interpreter, its own Redis connection — i.e.
    four workers) hammer one phone concurrently with wrong codes. Together they get
    exactly the configured budget, not four times it."""
    url, _ = auth_redis_url
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    wrong = [_wrong(code)] * 5

    procs = [_spawn_worker(url, phone, wrong) for _ in range(4)]
    results: list[str] = []
    for p in procs:
        out, err = p.communicate(timeout=60)
        assert p.returncode == 0, err
        results.extend(json.loads(out.strip().splitlines()[-1]))

    assert len(results) == 20
    assert results.count("invalid") == settings.otp_max_failures - 1   # 4 in total, not 16
    assert results.count("locked") == 20 - (settings.otp_max_failures - 1)
    assert results.count("ok") == 0
    # And the real code is dead for everyone.
    assert otp_service.verify_code(PURPOSE_LOGIN, phone, code).outcome is VerifyOutcome.LOCKED


def test_a_code_is_accepted_exactly_once_under_concurrent_use(auth_redis, auth_redis_url):
    """Race the SAME correct code from many connections at once: single-use must be
    atomic, so exactly one verification wins."""
    url, _ = auth_redis_url
    phone = unique_phone()
    code = otp_service.issue_code(PURPOSE_LOGIN, phone, phone)
    mac = otp_service._code_mac(PURPOSE_LOGIN, phone, "", code)
    keys = (otp_service._code_key(PURPOSE_LOGIN, phone), otp_service._fail_key(phone))

    n = 16
    barrier = threading.Barrier(n)
    statuses: list[int] = []
    lock = threading.Lock()

    def attempt():
        conn = Redis.from_url(url, decode_responses=True)
        try:
            barrier.wait(timeout=10)
            status, _ = conn.eval(otp_service._VERIFY_LUA, 2, *keys, mac,
                                  1000, settings.otp_failure_window_s)
            with lock:
                statuses.append(int(status))
        finally:
            conn.close()

    threads = [threading.Thread(target=attempt) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert len(statuses) == n
    assert statuses.count(1) == 1


def test_fixed_window_counter_always_has_a_ttl(auth_redis):
    count, ttl = otp_service.hit_fixed_window("unit", "someone", window_seconds=30)
    assert (count, ttl <= 30 and ttl > 0) == (1, True)
    count, _ = otp_service.hit_fixed_window("unit", "someone", window_seconds=30)
    assert count == 2
    keys = list(auth_redis.scan_iter("auth:win:unit:*"))
    assert len(keys) == 1 and auth_redis.ttl(keys[0]) > 0
    assert "someone" not in keys[0]


# ── delivery: sealing for the task queue ──────────────────────────────────────

def test_sealed_code_round_trips_and_hides_the_code():
    sealed = otp_service.seal_code("482913")
    assert "482913" not in sealed
    assert otp_service.unseal_code(sealed) == "482913"
    assert otp_service.seal_code("482913") != sealed          # fresh IV every time


def test_unseal_rejects_plaintext_garbage_and_stale_seals(monkeypatch):
    assert otp_service.unseal_code("482913") is None          # a pre-upgrade plaintext arg
    assert otp_service.unseal_code("not-a-token") is None
    sealed = otp_service.seal_code("482913")
    monkeypatch.setattr(settings, "otp_ttl_s", -120)           # → ttl = -60s: already stale
    assert otp_service.unseal_code(sealed) is None


def test_celery_dispatch_never_carries_the_plaintext_code(auth_redis, monkeypatch):
    from PE.weespas.services import auth_tasks, celery_helpers

    dispatched = []
    monkeypatch.setattr(settings, "celery_send_otp_enabled", True)
    monkeypatch.setattr(celery_helpers, "safe_delay",
                        lambda task, *a, **k: dispatched.append((task.name, a, k)))
    otp_service.deliver_code("+254700000001", "482913")

    assert len(dispatched) == 1
    name, args, kwargs = dispatched[0]
    assert name == "auth.send_otp"
    assert "482913" not in repr(args) + repr(kwargs)
    assert otp_service.unseal_code(args[1]) == "482913"
    assert auth_tasks.send_otp.ignore_result is True


def test_worker_opens_the_seal_and_drops_what_it_cannot_open(monkeypatch, caplog):
    from PE.weespas.services import auth_tasks

    delivered = []
    monkeypatch.setattr(sms_service, "send_otp", lambda phone, code: delivered.append((phone, code)) or True)

    assert auth_tasks.send_otp.run("+254700000002", otp_service.seal_code("771204")) is True
    assert delivered == [("+254700000002", "771204")]

    with caplog.at_level("DEBUG"):
        assert auth_tasks.send_otp.run("+254700000002", "771204") is False   # plaintext arg
    assert len(delivered) == 1
    assert "771204" not in caplog.text


# ── delivery providers ────────────────────────────────────────────────────────

def test_unconfigured_sms_does_not_deliver_and_does_not_log_the_code(monkeypatch, caplog):
    monkeypatch.setattr(settings, "sms_provider", "africastalking")
    monkeypatch.setattr(settings, "at_api_key", None)
    monkeypatch.setattr(settings, "debug", True)        # debug must change nothing
    with caplog.at_level("DEBUG"):
        assert sms_service.send_otp("+254712345678", "934857") is False
    assert "934857" not in caplog.text
    assert "+254712345678" not in caplog.text            # recipient is masked
    assert "NOT delivered" in caplog.text


def test_provider_failure_logs_neither_code_nor_message_body(monkeypatch, caplog):
    import types

    class _SMS:
        @staticmethod
        def send(message, recipients, **kw):
            # Africa's Talking echoes the message (which contains the code) on errors.
            raise RuntimeError(f"gateway rejected: {message}")

    fake = types.SimpleNamespace(initialize=lambda *a, **k: None, SMS=_SMS)
    monkeypatch.setitem(sys.modules, "africastalking", fake)
    monkeypatch.setattr(settings, "sms_provider", "africastalking")
    monkeypatch.setattr(settings, "at_api_key", "test-key-not-real")
    with caplog.at_level("DEBUG"):
        assert sms_service.send_otp("+254712345678", "660071") is False
    assert "660071" not in caplog.text


def test_test_outbox_writes_only_in_a_declared_test_environment(tmp_path, monkeypatch, caplog):
    outbox = tmp_path / "outbox.jsonl"
    monkeypatch.setattr(settings, "sms_provider", "test_outbox")
    monkeypatch.setattr(settings, "sms_test_outbox_path", str(outbox))
    monkeypatch.setattr(settings, "cookie_secure", False)

    # Declared test environment → written to the file, 0600, and NOT to the log.
    monkeypatch.setattr(settings, "app_env", "test")
    with caplog.at_level("DEBUG"):
        assert sms_service.send_otp("+254712345678", "550112") is True
    record = json.loads(outbox.read_text().strip())
    assert record["code"] == "550112" and record["to"] == "+254712345678"
    assert oct(outbox.stat().st_mode & 0o777) == "0o600"
    assert "550112" not in caplog.text

    # Same settings object but a production label (i.e. the boot guard was somehow
    # bypassed) → the provider itself refuses; nothing more is written.
    monkeypatch.setattr(settings, "app_env", "production")
    assert sms_service.send_otp("+254712345678", "550113") is False
    assert "550113" not in outbox.read_text()

    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "cookie_secure", True)
    assert sms_service.send_otp("+254712345678", "550114") is False
    assert "550114" not in outbox.read_text()


def test_test_outbox_does_not_write_through_a_symlink_or_into_uploads(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "sms_provider", "test_outbox")
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "cookie_secure", False)

    victim = tmp_path / "somewhere-else.txt"
    victim.write_text("untouched\n")
    link = tmp_path / "outbox.jsonl"
    link.symlink_to(victim)
    monkeypatch.setattr(settings, "sms_test_outbox_path", str(link))
    assert sms_service.send_otp("+254712345678", "770011") is False
    assert victim.read_text() == "untouched\n"

    served = tmp_path / "uploads" / "outbox.jsonl"
    served.parent.mkdir()
    monkeypatch.setattr(settings, "sms_test_outbox_path", str(served))
    assert sms_service.send_otp("+254712345678", "770012") is False
    assert not served.exists()


# ── configuration: safe defaults, fail-closed boot guard ──────────────────────

def _settings(**overrides) -> Settings:
    base = {"database_url": "sqlite://", "secret_key": "x" * 32}
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_shipped_defaults_are_the_safe_ones(monkeypatch):
    for var in ("DEBUG", "APP_ENV", "SMS_PROVIDER", "SMS_TEST_OUTBOX_PATH", "COOKIE_SECURE"):
        monkeypatch.delenv(var, raising=False)
    s = _settings()
    assert s.debug is False
    assert s.app_env == "production"
    assert s.sms_provider == "africastalking"
    assert s.is_test_outbox is False
    assert s.trusted_proxy_hops == 0


@pytest.mark.parametrize("overrides", [
    {"sms_provider": "test_outbox", "sms_test_outbox_path": "/tmp/x"},                       # app_env defaults to production
    {"sms_provider": "test_outbox", "sms_test_outbox_path": "/tmp/x", "app_env": "production"},
    {"sms_provider": "test_outbox", "sms_test_outbox_path": "/tmp/x", "app_env": "staging"},
    {"sms_provider": "test_outbox", "sms_test_outbox_path": "/tmp/x", "app_env": "test", "cookie_secure": True},
    {"sms_provider": "test_outbox", "app_env": "test"},                                     # no outbox path
    {"sms_provider": "test_outbox", "app_env": "test", "sms_test_outbox_path": "/srv/app/uploads/o.jsonl"},
    {"sms_provider": "console"},                                                            # unknown provider
])
def test_app_refuses_to_boot_with_an_unsafe_delivery_config(monkeypatch, overrides):
    for var in ("DEBUG", "APP_ENV", "SMS_PROVIDER", "SMS_TEST_OUTBOX_PATH", "COOKIE_SECURE"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(Exception) as exc:
        _settings(**overrides)
    assert "SMS_PROVIDER" in str(exc.value)


def test_test_outbox_is_accepted_only_with_an_explicit_non_production_env(monkeypatch):
    for var in ("DEBUG", "APP_ENV", "SMS_PROVIDER", "SMS_TEST_OUTBOX_PATH", "COOKIE_SECURE"):
        monkeypatch.delenv(var, raising=False)
    s = _settings(sms_provider="test_outbox", sms_test_outbox_path="/tmp/x", app_env="test")
    assert s.is_test_outbox is True


@pytest.mark.parametrize("name", [
    "otp_ttl_s", "otp_failure_window_s", "otp_send_window_s", "otp_ip_send_window_s",
    "auth_ip_attempt_window_s", "login_failure_window_s", "registration_pending_ttl_s",
])
@pytest.mark.parametrize("value", [0, -1])
def test_app_refuses_to_boot_with_a_window_that_would_disable_a_limit(monkeypatch, name, value):
    """EXPIRE key 0 deletes the key: a zero window silently turns the counter off."""
    for var in ("DEBUG", "APP_ENV", "SMS_PROVIDER", "SMS_TEST_OUTBOX_PATH", "COOKIE_SECURE"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(Exception) as exc:
        _settings(**{name: value})
    assert name.upper() in str(exc.value)


@pytest.mark.parametrize("overrides", [
    {"otp_max_failures": 0}, {"otp_send_max": 0}, {"otp_send_cooldown_s": -1},
    {"login_max_failures": -1}, {"trusted_proxy_hops": -1},
])
def test_app_refuses_to_boot_with_nonsense_limits(monkeypatch, overrides):
    for var in ("DEBUG", "APP_ENV", "SMS_PROVIDER", "SMS_TEST_OUTBOX_PATH", "COOKIE_SECURE"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(Exception):
        _settings(**overrides)
