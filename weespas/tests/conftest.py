"""Shared pytest setup for the Weespas backend.

This MUST run before any `core.config` / `core.database` import so that:

  * the now-required `DATABASE_URL` / `SECRET_KEY` settings resolve, and
  * tests never touch the live Postgres `commercial` database — we point the
    engine at a throwaway local SQLite file instead.

pytest imports `conftest.py` before collecting test modules, so setting the
env vars at module top-level here is early enough.
"""

import os
import sys
import tempfile
from pathlib import Path

# The codebase imports everything via the `PE.weespas.*` namespace (main.py,
# routers, services all do). The import root is the parent of `PE/` — three levels
# up from this file (tests/conftest.py → weespas → PE → <repo root>). Put it on
# sys.path so `import PE.weespas...` resolves under pytest regardless of CWD, and
# so every test shares ONE module/Base registry (mixing short + namespaced imports
# would double-register the SQLAlchemy mappers).
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# Startup retires the pre-M3 Redis checkpoint (services/revocation_outbox.fence_legacy_store).
# Tests must never reach for whatever Redis the developer runs on localhost: off here, and
# exercised explicitly by the tests that cover it.
os.environ.setdefault("LEGACY_STORE_FENCE_ON_STARTUP", "false")
# The same for Celery: the default broker (redis://localhost:6379/1) — and a developer's weespas/.env — is the
# broker of the LOCAL STACK, whose workers write to the real database: a test's .delay() then ran there (observed:
# metering events for test users reaching the development database). Tests publish into Celery's in-process memory
# transport instead; WEESPAS_TEST_CELERY_BROKER_URL selects a disposable broker explicitly. Assigned, not
# defaulted: an exported CELERY_BROKER_URL must not route a test run to live workers either.
os.environ["CELERY_BROKER_URL"] = os.environ.get("WEESPAS_TEST_CELERY_BROKER_URL", "memory://")
os.environ["CELERY_RESULT_BACKEND"] = os.environ.get("WEESPAS_TEST_CELERY_RESULT_BACKEND", "cache+memory://")
# This suite IS a test stack: a SQLite file whose schema start-up builds with create_all. Declared,
# because the setting defaults to production, where start-up only VERIFIES a PostgreSQL schema and
# connection (core/schema_check.py). Tests of production behaviour build their own Settings.
os.environ.setdefault("APP_ENV", "test")
# A developer's weespas/.env (DATABASE_SCHEMA_STARTUP=verify, for the local PostgreSQL stack) would otherwise make
# every app start-up in this suite refuse its SQLite database. Empty — set, so it outranks the .env file — means
# "from APP_ENV" (config.schema_startup_mode): create here, verify in the tests that build production Settings.
os.environ.setdefault("DATABASE_SCHEMA_STARTUP", "")

# A disposable SQLite DB just for the test process. Created lazily by
# SQLAlchemy; removed at session end (see _cleanup fixture below). The directory is
# private to THIS process: a fixed path in the shared temp dir let two concurrent runs
# (two checkouts, or CI-equivalent runs side by side) share one database — and the
# first to finish deleted it under the other.
_TEST_DB_DIR = Path(tempfile.mkdtemp(prefix="weespas-test-"))
_TEST_DB = _TEST_DB_DIR / "weespas_test.sqlite3"

os.environ.setdefault("DATABASE_URL", f"sqlite:///{_TEST_DB}")
os.environ.setdefault("SECRET_KEY", "test-only-secret-not-used-in-prod")
os.environ.setdefault("DEBUG", "true")

import pytest


@pytest.fixture(scope="session", autouse=True)
def _cleanup_test_db():
    yield
    _shutil.rmtree(_TEST_DB_DIR, ignore_errors=True)


# ---------------------------------------------------------------------------
# Authentication test support (one-time codes, sign-up, account lifecycle)
#
# One-time-code state lives in Redis and every decision is a Lua script, so these
# tests run against a REAL Redis — a Python re-implementation of the scripts would
# only prove that the re-implementation agrees with itself. Resolution order:
#
#   1. $WEESPAS_TEST_REDIS_URL        — a Redis you provide (use a disposable DB).
#   2. a private `redis-server` spawned on a unix socket in pytest's tmp dir
#      (no TCP port, nothing shared, torn down with the session).
#   3. neither available → the auth tests are SKIPPED with a visible reason —
#      unless $WEESPAS_REQUIRE_AUTH_TESTS=1 (set this in CI), in which case they
#      FAIL: a green run must never mean "authentication was not tested".
#
# No test ever sends an SMS: delivery is replaced by an in-memory recorder
# (`sms_outbox`). Production delivery code is not altered to make that possible.
# ---------------------------------------------------------------------------
import shutil as _shutil
import subprocess as _subprocess
import time as _time


def _no_redis(reason: str):
    if os.environ.get("WEESPAS_REQUIRE_AUTH_TESTS", "").strip().lower() in {"1", "true", "yes"}:
        pytest.fail(f"{reason} (WEESPAS_REQUIRE_AUTH_TESTS is set, so this is a failure, not a skip)")
    pytest.skip(reason)


@pytest.fixture(scope="session")
def auth_redis_url(tmp_path_factory):
    external = os.environ.get("WEESPAS_TEST_REDIS_URL")
    if external:
        yield external, False
        return
    exe = _shutil.which("redis-server")
    if not exe:
        _no_redis("auth tests need Redis: set WEESPAS_TEST_REDIS_URL or install redis-server")
    workdir = tmp_path_factory.mktemp("redis")
    sock = workdir / "r.sock"
    proc = _subprocess.Popen(
        [exe, "--port", "0", "--unixsocket", str(sock), "--unixsocketperm", "700",
         "--save", "", "--appendonly", "no", "--dir", str(workdir)],
        stdout=_subprocess.DEVNULL, stderr=_subprocess.DEVNULL,
    )
    try:
        deadline = _time.time() + 10
        while not sock.exists():
            if proc.poll() is not None or _time.time() > deadline:
                _no_redis("could not start a private redis-server for the auth tests")
            _time.sleep(0.05)
        yield f"unix://{sock}", True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


@pytest.fixture
def auth_redis(auth_redis_url, monkeypatch):
    """Point the one-time-code service at the test Redis and reset the tunables to
    their shipped defaults, so a test that changes one can't leak into the next."""
    from redis import Redis

    from PE.weespas.core.config import settings
    from PE.weespas.services import otp_service

    url, owned = auth_redis_url
    client = Redis.from_url(url, decode_responses=True,
                            socket_connect_timeout=2, socket_timeout=2)
    if owned:
        client.flushdb()          # private instance only — never flush one we were handed
    monkeypatch.setattr(otp_service, "_client", client)
    for name, value in {
        "otp_ttl_s": 300, "otp_max_failures": 5, "otp_failure_window_s": 900,
        "otp_send_cooldown_s": 60, "otp_send_max": 3, "otp_send_window_s": 900,
        "otp_ip_send_max": 30, "otp_ip_send_window_s": 900,
        "auth_ip_attempt_max": 100, "auth_ip_attempt_window_s": 900,
        "registration_pending_ttl_s": 900, "login_max_failures": 10,
        "login_failure_window_s": 900, "trusted_proxy_hops": 0,
        "sms_provider": "africastalking", "app_env": "production",
        "sms_test_outbox_path": "", "celery_send_otp_enabled": False,
        # app_env is production above for the AUTH semantics under test; the database is still this
        # suite's SQLite file, built by create_all at app start-up (verify mode needs PostgreSQL).
        "database_schema_startup": "create",
    }.items():
        monkeypatch.setattr(settings, name, value)
    yield client
    client.close()


@pytest.fixture
def sms_outbox(monkeypatch):
    """Capture what WOULD have been texted: a list of (phone, code). Replaces the SMS
    provider call only — code generation, storage and limits are the real ones."""
    from PE.weespas.services import sms_service

    sent: list[tuple[str, str]] = []

    def _record(phone: str, code: str) -> bool:
        sent.append((phone, code))
        return True

    monkeypatch.setattr(sms_service, "send_otp", _record)
    return sent
