"""M10 / WP-C10 — the receipt notice over RUNNING SERVICES: separate operating-system processes talking HTTP on
loopback, each on its own database credential. (tests/test_receipt_integration_weespas.py runs both applications in
ONE interpreter through an httpx transport; this module is the running-services verification.)

    ┌──────────────────────┐  HTTP (real Weespas tokens; every request introspected at Weespas, which issues the
    │ Commerce API uvicorn │◀─ database assertion the Commerce database verifies)
    │ role commerce_app    │─── shop order paid by a MANAGER → payment + settlement + receipt + outbox event, ONE txn
    └──────────────────────┘
    ┌──────────────────────┐ ×2  python -m PE.commerce.services.receipt_outbox (its own loop, interval 1 s)
    │ receipt dispatcher   │     DATABASE_URL and COMMERCE_SWEEPER_DATABASE_URL = role commerce_sweeper (purpose
    │ role commerce_sweeper│     "sweeper"); the two processes share one advisory lock
    └──────────┬───────────┘
               │ POST /internal/commerce/receipt-issued (X-Service-Secret)
    ┌──────────▼───────────┐
    │ fault proxy process  │  tests/receipt_cross_service_proxy.py: reset / hang / 503 / garbage before delivery,
    │ (loopback)           │  lost answer / 502 / garbage / truncated after delivery, listener closed (ECONNREFUSED)
    └──────────┬───────────┘
    ┌──────────▼───────────┐
    │ Weespas API uvicorn  │  APP_ENV=test (sign-up codes to the test SMS outbox file), its own database; the
    │ + Redis              │  consumer files ONE inbox notification per event; external channels disabled
    └──────────────────────┘

The Commerce database is a DISPOSABLE database provisioned with the PRODUCTION role model (tests/operations_pg_support.py
build_database: owner / migrator / commerce_app / the purpose roles / the verifier; schema installed by the migration
path; the Commerce API starts with DATABASE_SCHEMA_STARTUP=verify, so it refuses a role that is not a restricted
runtime role). The financial authority is the EXISTING test-only SYNTHETIC Owner decision (tests/finance_support.py
TEST_AUTHORITY, signed by the synthetic Owner key of tests/owner_decision_support.py, registered in this disposable
database only) — and the suite first proves that without it the Manager is refused (default deny).

Nothing leaves loopback: no provider is configured (SMS goes to the test outbox file, the receipt channels push / SMS /
WhatsApp are disabled by configuration and have no provider), eTIMS is disabled. Under ci/test-receipt-cross-service.sh
the whole stack runs in a NETWORK NAMESPACE whose only interface is loopback, so an external call is impossible; the
evidence records whether that was the case (``network_isolated``).

Prerequisites: COMMERCE_TEST_PG_URL (a disposable PostgreSQL + PostGIS, superuser — ci/lib.sh pe_start_pg), redis-server,
the Weespas interpreter (WEESPAS_PYTHON, default .ci-work/venvs/weespas/bin/python). Missing: SKIPPED with the reason —
and PE_REQUIRE_RECEIPT_CROSS_SERVICE=1 turns that skip into a FAILURE. Evidence (RECEIPT_CROSS_SERVICE_OUT, outside the
repository): receipt-cross-service.json (processes, ports, roles, measured counts) and every process's log.

CONSENT AND CHANNEL SAFETY (2026-12-17; tests 6 and 7). The Weespas process is restarted with the external receipt
channels ENABLED by configuration and a FAKE provider registered for each (tests/receipt_cross_service_fake_channels.py:
the real Weespas application, launched through a wrapper that registers a provider POSTing the hand-over to a separate
loopback process which records it and sends nothing). The decision whether a provider is called stays the real code's
(weespas/services/receipt_channels.py): a channel is used only with the customer's RECORDED consent (push:
``users.notify_push``, granted and withdrawn through the real profile API ``PATCH /auth/me``; SMS / WhatsApp: no receipt
consent is recorded anywhere, so nobody has given it); a denied or unavailable channel triggers no fallback to a
channel the customer did not consent to; a withdrawal stops the next use; a retried delivery never hands a message
over twice. Tests 1–5 are unchanged and still run with every external channel disabled.

Synthetic accounts, shop, items and amounts only. Telephone numbers are in +254 199 (the Communications Authority of
Kenya's shared resource for network testing).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

REPO = Path(__file__).resolve().parents[2]
_PG_URL = os.getenv("COMMERCE_TEST_PG_URL")
_REQUIRED = os.environ.get("PE_REQUIRE_RECEIPT_CROSS_SERVICE", "").strip().lower() in {"1", "true", "yes"}
WEESPAS_PYTHON = os.environ.get("WEESPAS_PYTHON") or str(REPO / ".ci-work" / "venvs" / "weespas" / "bin" / "python")
COMMERCE_PYTHON = os.environ.get("COMMERCE_PYTHON") or sys.executable
PROXY_SCRIPT = Path(__file__).with_name("receipt_cross_service_proxy.py")
FAKE_CHANNELS_SCRIPT = Path(__file__).with_name("receipt_cross_service_fake_channels.py")
_EXPECT_ISOLATED = os.environ.get("PE_RECEIPT_XS_EXPECT_ISOLATED", "").strip().lower() in {"1", "true", "yes"}
API = "/api/v1"
EXTERNAL = ("push", "sms", "whatsapp")
BOUND = 8                                          # core/config.py receipt_outbox_max_attempts (engineering default)
TIMEOUT_S = 1.0                                    # RECEIPT_EVENTS_TIMEOUT_S of the dispatcher processes
HANG_S = 1.6                                       # the proxy's hang: longer than the dispatcher's timeout
FAULT_CODES = {"reset": "unreachable", "hang": "timeout", "503": "http-503", "garbage-before": "answer-invalid",
               "lost": "timeout", "502-after": "http-502", "garbage-after": "answer-invalid",
               "truncated-after": "unreachable"}
BEFORE = ("reset", "hang", "503", "garbage-before")
AFTER = ("lost", "502-after", "garbage-after", "truncated-after")
PASSWORD = f"Xs-{secrets.token_urlsafe(12)}-9a"     # generated per run; no credential is written in this file
METRICS: dict = {}


def _missing() -> list[str]:
    out = []
    if not _PG_URL:
        out.append("COMMERCE_TEST_PG_URL (a disposable PostgreSQL + PostGIS) is not set")
    if not shutil.which("redis-server"):
        out.append("redis-server is not installed")
    if not Path(WEESPAS_PYTHON).exists():
        out.append(f"the Weespas interpreter {WEESPAS_PYTHON} does not exist (WEESPAS_PYTHON)")
    return out


def _say(line: str) -> None:
    print(f"[C10-XS] {line}", flush=True)


def _network_isolated() -> dict:
    import socket
    # the interfaces of THIS process's network namespace (/sys/class/net shows the namespace sysfs was mounted in)
    ifaces = sorted(name for _i, name in socket.if_nameindex())
    probe = "not attempted"
    s = socket.socket()
    s.settimeout(1.0)
    try:
        s.connect(("192.0.2.1", 9))              # TEST-NET-1 (RFC 5737): never a real host
        probe = "connected (NOT isolated)"
    except OSError as exc:
        probe = f"{type(exc).__name__}: errno {getattr(exc, 'errno', None)}"
    finally:
        s.close()
    return {"interfaces": ifaces, "isolated": ifaces == ["lo"], "external_probe": probe}


def _free_ports(n: int) -> list[int]:
    import socket
    held = [socket.socket() for _ in range(n)]
    for s in held:
        s.bind(("127.0.0.1", 0))
    ports = [s.getsockname()[1] for s in held]
    for s in held:
        s.close()
    return ports


def _url(u) -> str:
    return u.render_as_string(hide_password=False)


# ----------------------------------------------------------------- the stack ------------------------------------------

class Stack:
    def __init__(self):
        from .operations_pg_support import build_database
        self.dir = Path(tempfile.mkdtemp(prefix="pe-c10xs-"))
        self.root = self.dir / "root"
        self.root.mkdir()
        (self.root / "PE").symlink_to(REPO)
        self.procs: dict[str, subprocess.Popen] = {}
        self.specs: dict[str, tuple] = {}
        self.records: dict[str, dict] = {}
        self.history: list[dict] = []
        names = ("redis", "weespas", "commerce", "proxy", "control")
        self.ports = dict(zip(names, _free_ports(len(names))))
        self.urls = {k: f"http://127.0.0.1:{self.ports[k]}" for k in ("weespas", "commerce", "proxy", "control")}
        self.secret = secrets.token_urlsafe(32)                 # Commerce's own credential at Weespas
        self.outbox = self.dir / "sms-test-outbox.jsonl"
        # Commerce: the production role model, built as tests/operations_pg_support.py builds it
        self.it = build_database("rxs")
        self.tag = self.it.name
        self.weespas_db = "wxs_" + uuid.uuid4().hex[:10]
        from .test_schema_postgis import _admin
        _admin(f"CREATE DATABASE {self.weespas_db}")
        self.weespas_url = _url(make_url(_PG_URL).set(database=self.weespas_db))

    # -- processes
    def base_env(self) -> dict:
        return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", str(self.dir)),
                "LANG": "C.UTF-8", "TMPDIR": str(self.dir), "PYTHONPATH": str(self.root),
                "PYTHONDONTWRITEBYTECODE": "1"}

    def spawn(self, name: str, argv: list, env: dict, cwd: Path, *, role: str | None = None, port: int | None = None):
        self.specs[name] = (argv, env, cwd, role, port)
        log = (self.dir / f"{name}.log").open("a")
        p = subprocess.Popen([str(a) for a in argv], env={**self.base_env(), **env}, cwd=cwd, stdout=log,
                             stderr=subprocess.STDOUT, start_new_session=True)
        self.procs[name] = p
        rec = {"process": name, "pid": p.pid, "port": port, "db_role": role,
               "argv": [Path(str(a)).name if i == 0 else str(a) for i, a in enumerate(argv)],
               "started_at": dt.datetime.now(dt.timezone.utc).isoformat()}
        self.records[name] = rec
        self.history.append(dict(rec, event="start"))
        return p

    def stop(self, name: str, sig=signal.SIGTERM) -> None:
        p = self.procs.pop(name)
        try:
            os.killpg(p.pid, sig)
        except ProcessLookupError:
            pass
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait(timeout=10)
        self.history.append({"process": name, "pid": p.pid, "event": f"stop({signal.Signals(sig).name})",
                             "returncode": p.returncode, "at": dt.datetime.now(dt.timezone.utc).isoformat()})

    def restart(self, name: str) -> None:
        argv, env, cwd, role, port = self.specs[name]
        self.spawn(name, argv, env, cwd, role=role, port=port)

    def wait_http(self, name: str, url: str, tries: int = 240) -> None:
        for _ in range(tries):
            p = self.procs.get(name)
            if p is not None and p.poll() is not None:
                break
            try:
                if httpx.get(url, timeout=2).status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        raise RuntimeError(f"{name} did not come up at {url}:\n{self.log_tail(name)}")

    def log_tail(self, name: str, n: int = 4000) -> str:
        f = self.dir / f"{name}.log"
        return f.read_text(errors="replace")[-n:] if f.exists() else ""

    # -- start
    def start(self) -> None:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.jwt_private = self.dir / "jwt-private.pem"
        self.jwt_public = self.dir / "jwt-public.pem"
        self.jwt_private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                       serialization.NoEncryption()))
        os.chmod(self.jwt_private, 0o600)
        self.jwt_public.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                                  serialization.PublicFormat.SubjectPublicKeyInfo))
        # the session authority's database-assertion key: the one build_database registered in the Commerce
        # database (purpose tenant, presenter commerce_app) — its private half goes to the Weespas process only
        self.authority_key = self.dir / "authority-db-assertion.pem"
        self.authority_key.write_text(self.it.signer.private_pem)
        os.chmod(self.authority_key, 0o600)

        self.spawn("redis", ["redis-server", "--port", self.ports["redis"], "--bind", "127.0.0.1", "--save", "",
                             "--appendonly", "no", "--dir", self.dir], {}, self.dir, port=self.ports["redis"])
        redis = f"redis://127.0.0.1:{self.ports['redis']}"
        self.wenv = {
            "APP_ENV": "test", "SMS_PROVIDER": "test_outbox", "SMS_TEST_OUTBOX_PATH": str(self.outbox),
            "COOKIE_SECURE": "false", "DATABASE_URL": self.weespas_url, "SECRET_KEY": secrets.token_urlsafe(48),
            "REDIS_URL": f"{redis}/0", "AUTH_EPOCH_REDIS_URL": f"{redis}/5", "CELERY_BROKER_URL": f"{redis}/1",
            "CELERY_RESULT_BACKEND": f"{redis}/1", "INSAR_JWT_PRIVATE_KEY_PATH": str(self.jwt_private),
            "INSAR_JWT_PUBLIC_KEY_PATH": str(self.jwt_public), "OTP_SEND_COOLDOWN_S": "1",
            "COMMERCE_INTROSPECTION_SECRET": self.secret,
            "AUTHORITY_DB_ASSERTION_KEY_PATH": str(self.authority_key), "AUTHORITY_DB_ASSERTION_KID": self.it.signer.kid,
            "COMMERCE_PUBLIC_URL": self.urls["commerce"],
            # the receipt channels: OFF (their production default, stated explicitly); no provider exists
            "RECEIPT_CHANNEL_PUSH_ENABLED": "false", "RECEIPT_CHANNEL_SMS_ENABLED": "false",
            "RECEIPT_CHANNEL_WHATSAPP_ENABLED": "false",
            # no payment provider: the Daraja host is the discard port on loopback (ci/lib.sh pe_forbid_live_providers)
            "MPESA_ENV": "sandbox", "MPESA_BASE_URL": "http://127.0.0.1:9", "MPESA_CALLBACK_URL": "", "PAYMENT_RAIL": "stub",
        }
        wcwd = self.dir / "weespas-cwd"
        wcwd.mkdir()
        r = subprocess.run([WEESPAS_PYTHON, "-c", "import PE.weespas.main; from PE.weespas.core.database import "
                            "create_tables; create_tables()"], env={**self.base_env(), **self.wenv}, cwd=wcwd,
                           capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, f"Weespas schema: {r.stderr[-3000:]}"
        self.spawn("weespas", [WEESPAS_PYTHON, "-m", "uvicorn", "PE.weespas.main:app", "--host", "127.0.0.1",
                               "--port", self.ports["weespas"]], self.wenv, wcwd, role="(disposable superuser)",
                   port=self.ports["weespas"])

        it = self.it
        role_url = lambda base: _url(it.url(it.role(base)))     # noqa: E731
        purposes = {"COMMERCE_SWEEPER_DATABASE_URL": role_url("commerce_sweeper"),
                    "COMMERCE_REFERENCES_DATABASE_URL": role_url("commerce_references"),
                    "COMMERCE_STAFF_DATABASE_URL": role_url("commerce_staff"),
                    "COMMERCE_RANKING_DATABASE_URL": role_url("commerce_ranking"),
                    "COMMERCE_WEESSTOCK_DATABASE_URL": role_url("commerce_weesstock")}
        common = {"COMMERCE_ENV": "development", "DATABASE_SCHEMA_STARTUP": "verify",
                  "COMMERCE_JWT_PUBLIC_KEY_PATH": str(self.jwt_public), "WEESPAS_INTROSPECTION_SECRET": self.secret,
                  "ETIMS_ENABLED": "false", "MPESA_BASE_URL": "http://127.0.0.1:9", "PAYMENT_RAIL": "stub"}
        self.cenv = {**common, **purposes, "DATABASE_URL": role_url("commerce_app"), "REDIS_URL": f"{redis}/3",
                     "WEESPAS_URL": self.urls["weespas"], "WEESPAS_AUTHORITY_URL": self.urls["weespas"],
                     "RECEIPT_OUTBOX_ENABLED": "false"}       # the API process dispatches nothing (no loop runs in it)
        ccwd = self.dir / "commerce-cwd"
        ccwd.mkdir()
        self.spawn("commerce", [COMMERCE_PYTHON, "-m", "uvicorn", "PE.commerce.main:app", "--host", "127.0.0.1",
                                "--port", self.ports["commerce"]], self.cenv, ccwd,
                   role=it.role("commerce_app"), port=self.ports["commerce"])

        self.spawn("proxy", [COMMERCE_PYTHON, PROXY_SCRIPT, "--listen", self.ports["proxy"], "--upstream",
                             self.ports["weespas"], "--control", self.ports["control"], "--hang-seconds", HANG_S],
                   {}, self.dir, port=self.ports["proxy"])
        # the dispatcher: ONLY the sweeper credential (DATABASE_URL is the sweeper's too: it holds no commerce_app
        # credential at all); it reaches Weespas through the proxy
        self.denv = {**common, "DATABASE_URL": role_url("commerce_sweeper"),
                     "COMMERCE_SWEEPER_DATABASE_URL": role_url("commerce_sweeper"),
                     "WEESPAS_URL": self.urls["proxy"], "WEESPAS_AUTHORITY_URL": self.urls["proxy"],
                     "RECEIPT_OUTBOX_ENABLED": "true", "RECEIPT_OUTBOX_INTERVAL_SECONDS": "1",
                     "RECEIPT_OUTBOX_BACKOFF_SECONDS": "1", "RECEIPT_OUTBOX_BACKOFF_MAX_SECONDS": "3",
                     "RECEIPT_EVENTS_TIMEOUT_S": str(TIMEOUT_S)}
        self.dcwd = self.dir / "dispatcher-cwd"
        self.dcwd.mkdir()
        self.wait_http("weespas", f"{self.urls['weespas']}/health")
        self.wait_http("commerce", f"{self.urls['commerce']}/health")
        self.wait_http("proxy", f"{self.urls['control']}/stats")
        for name in ("dispatcher-1", "dispatcher-2"):
            self.spawn(name, [COMMERCE_PYTHON, "-m", "PE.commerce.services.receipt_outbox"], self.denv, self.dcwd,
                       role=it.role("commerce_sweeper"))
        time.sleep(2)
        for name in ("dispatcher-1", "dispatcher-2"):
            assert self.procs[name].poll() is None, f"{name} exited:\n{self.log_tail(name)}"

    # -- consent / channel-safety scenarios (tests 6, 7): a FAKE provider process and Weespas relaunched around it
    def start_fake_channels(self) -> None:
        """The fake external adapter as its own loopback process (records hand-overs, sends nothing)."""
        if "fake" not in self.ports:
            (self.ports["fake"],) = _free_ports(1)
            self.urls["fake"] = f"http://127.0.0.1:{self.ports['fake']}"
        self.spawn("fake-channels", [COMMERCE_PYTHON, FAKE_CHANNELS_SCRIPT, "--listen", self.ports["fake"]], {},
                   self.dir, port=self.ports["fake"])
        self.wait_http("fake-channels", f"{self.urls['fake']}/stats")

    def relaunch_weespas(self, *, channels: dict[str, bool] | None, mode: str = "") -> None:
        """Stop Weespas and start it again on the SAME database, keys and secret. ``channels`` None: exactly as
        ``start`` launched it (every external channel disabled, the plain application, no provider). Otherwise: the
        given channels enabled by configuration, precedence ``mode``, and the fake providers registered by the
        launcher (tests/receipt_cross_service_fake_channels.py) — the application code itself is the same."""
        self.stop("weespas")
        wcwd = self.dir / "weespas-cwd"
        if channels is None:
            env, target, extra = dict(self.wenv), "PE.weespas.main:app", []
        else:
            appdir = self.dir / "fake-app"                       # holds the launcher module only
            appdir.mkdir(exist_ok=True)
            link = appdir / FAKE_CHANNELS_SCRIPT.name
            if not link.exists():
                link.symlink_to(FAKE_CHANNELS_SCRIPT)
            env = {**self.wenv, "RECEIPT_XS_FAKE_CHANNELS_URL": self.urls["fake"], "RECEIPT_CHANNEL_MODE": mode,
                   **{f"RECEIPT_CHANNEL_{c.upper()}_ENABLED": "true" if channels.get(c) else "false"
                      for c in EXTERNAL}}
            target, extra = f"{FAKE_CHANNELS_SCRIPT.stem}:app", ["--app-dir", appdir]
        self.spawn("weespas", [WEESPAS_PYTHON, "-m", "uvicorn", target, *extra, "--host", "127.0.0.1",
                               "--port", self.ports["weespas"]], env, wcwd, role="(disposable superuser)",
                   port=self.ports["weespas"])
        self.records["weespas"]["receipt_channels"] = (
            "as shipped: all disabled, no provider" if channels is None
            else {"enabled": sorted(c for c in EXTERNAL if channels.get(c)), "mode": mode, "providers": "FAKE (loopback)"})
        self.history[-1]["receipt_channels"] = self.records["weespas"]["receipt_channels"]
        self.wait_http("weespas", f"{self.urls['weespas']}/health")

    def fake(self, method: str, path: str, body: dict | None = None):
        r = httpx.request(method, self.urls["fake"] + path, json=body, timeout=10)
        assert r.status_code == 200, r.text
        return r.json()

    def fake_log(self) -> list[dict]:
        """Every hand-over any fake-adapter process of this run was given (a stopped process's ledger is archived)."""
        return list(getattr(self, "fake_archive", [])) + (self.fake("GET", "/log") if "fake-channels" in self.procs else [])

    def stop_fake_channels(self) -> None:
        self.fake_archive = self.fake_log()
        self.stop("fake-channels")

    def start_dispatchers(self) -> None:
        for name in ("dispatcher-1", "dispatcher-2"):
            self.restart(name)

    def close(self, out: Path | None) -> None:
        for name in list(self.procs):
            try:
                self.stop(name)
            except Exception:                                    # noqa: BLE001 - best effort at teardown
                pass
        if out is not None:
            out.mkdir(parents=True, exist_ok=True)
            for f in self.dir.glob("*.log"):
                shutil.copy(f, out / f.name)
            if self.outbox.exists():
                shutil.copy(self.outbox, out / "weespas-sms-test-outbox.jsonl")
        from .operations_pg_support import drop_database
        from .test_schema_postgis import _admin
        try:
            drop_database(self.it)
        finally:
            _admin(f"DROP DATABASE IF EXISTS {self.weespas_db} WITH (FORCE)")
            shutil.rmtree(self.dir, ignore_errors=True)

    # -- control of the proxy
    def ctl(self, method: str, path: str, body: dict | None = None):
        r = httpx.request(method, self.urls["control"] + path, json=body, timeout=10)
        assert r.status_code == 200, r.text
        return r.json()

    # -- reads with the OWNER's rights (the truth, whatever a policy shows a runtime role)
    def q(self, sql: str, **params) -> list[tuple]:
        with self.it.engine("owner").connect() as c:
            return [tuple(r) for r in c.execute(text(sql), params)]

    def wq(self, sql: str, **params) -> list[tuple]:
        eng = create_engine(self.weespas_url)
        try:
            with eng.connect() as c:
                return [tuple(r) for r in c.execute(text(sql), params)]
        finally:
            eng.dispose()


# ----------------------------------------------------------------- people and HTTP ------------------------------------

def _code_for(stack: Stack, phone: str) -> str:
    for _ in range(200):
        if stack.outbox.exists():
            hits = [json.loads(x) for x in stack.outbox.read_text().splitlines() if x.strip()]
            hits = [h for h in hits if h.get("to") == phone]
            if hits:
                return hits[-1]["code"]
        time.sleep(0.1)
    raise AssertionError(f"no sign-up code for {phone}")


def signup(stack: Stack, tag: str) -> dict:
    w = f"{stack.urls['weespas']}{API}"
    phone = "+254199" + "".join(secrets.choice("0123456789") for _ in range(6))
    email = f"{tag}-{secrets.token_hex(4)}@c10-xs.example"
    r = httpx.post(f"{w}/auth/register", json={"name": f"Synthetic {tag}", "email": email, "phone": phone,
                                               "password": PASSWORD}, timeout=30)
    assert r.status_code == 202, r.text
    done = httpx.post(f"{w}/auth/register/verify", json={"registration_id": r.json()["registration_id"],
                                                         "otp": _code_for(stack, phone)}, timeout=30)
    assert done.status_code == 201, done.text
    token = done.json()["token"]
    ct = httpx.get(f"{w}/commerce/session-token", headers={"Authorization": f"Bearer {token}"}, timeout=30)
    assert ct.status_code == 200, ct.text
    import base64
    body = token.split(".")[1]
    sub = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["sub"]
    return {"tag": tag, "sub": sub, "weespas": token, "commerce": ct.json()["token"], "phone": phone}


class C:
    """Commerce over HTTP as one person."""

    def __init__(self, stack: Stack, person: dict):
        self.base, self.h = stack.urls["commerce"] + API, {"Authorization": f"Bearer {person['commerce']}"}

    def req(self, method: str, path: str, *, key: str | None = None, **kw) -> httpx.Response:
        headers = dict(self.h)
        if key:
            headers["Idempotency-Key"] = key
        return httpx.request(method, self.base + path, headers=headers, timeout=60, **kw)


def ok(r: httpx.Response, status: int = 200):
    assert r.status_code == status, f"{r.request.method} {r.request.url.path}: {r.status_code} {r.text[:800]}"
    return r.json() if r.content else None


def inbox(stack: Stack, person: dict) -> list[dict]:
    """The customer's inbox through the REAL Weespas HTTP API, every page."""
    out, before = [], None
    while True:
        params = {"limit": 100, **({"before": before} if before else {})}
        page = ok(httpx.get(f"{stack.urls['weespas']}{API}/notifications", params=params,
                            headers={"Authorization": f"Bearer {person['weespas']}"}, timeout=30))
        out += page
        if len(page) < 100:
            return [n for n in out if n.get("kind") == "commerce_receipt"]
        before = page[-1]["created_at"]


_IDS = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_STAMPS = re.compile(r"\d{4}-\d{2}-\d{2}[T ][0-9:.]+(?:[+-]\d{2}:\d{2}|Z)?")


def private_strings(order: dict, receipt: dict) -> list[str]:
    total = int(order["total_cents"])
    return [str(total), f"{total / 100:.2f}", f"{total / 100:,.2f}", str(receipt["subtotal_cents"]), "Synthetic item",
            "cash", "Cash", receipt["receipt_hash"], receipt["chain_tip_hash"], "commission", "KES"]


def assert_no_leak(texts: list[str], sold: list[tuple[dict, dict]]) -> None:
    for t in texts:
        t = _STAMPS.sub("<at>", _IDS.sub("<id>", t))
        for order, receipt in sold:
            for private in private_strings(order, receipt):
                assert private not in t, (private, t)


def wait_until(pred, timeout: float, what: str, step: float = 0.5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(step)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


# ----------------------------------------------------------------- fixtures -------------------------------------------

@pytest.fixture(scope="module")
def stack():
    missing = _missing()
    if missing:
        msg = "running-services receipt stack prerequisites missing: " + "; ".join(missing)
        if _REQUIRED:
            pytest.fail(msg + " (PE_REQUIRE_RECEIPT_CROSS_SERVICE=1)")
        pytest.skip(msg)
    out = Path(os.environ["RECEIPT_CROSS_SERVICE_OUT"]) if os.environ.get("RECEIPT_CROSS_SERVICE_OUT") else None
    if out is not None:
        assert not str(out.resolve()).startswith(str(REPO.resolve())), "evidence is written outside the repository"
    started = time.time()
    s = Stack()                                                     # builds the databases (dropped by close)
    try:
        s.start()
        s.isolation = _network_isolated()
        _say(f"stack up in {time.time() - started:.1f}s; network {s.isolation}")
        s.people = {t: signup(s, t) for t in ("owner", "manager", "cust-1", "cust-2", "cust-3", "cust-4")}
        s.customers = ["cust-1", "cust-2", "cust-3", "cust-4"]
        owner, manager = C(s, s.people["owner"]), C(s, s.people["manager"])
        biz = ok(owner.req("POST", "/businesses", json={"trading_name": "Synthetic XS trading"}), 201)
        s.shop_name = "Synthetic Duka XS"
        shop = ok(owner.req("POST", "/shops", json={"name": s.shop_name, "display_name": "storefront xs",
                                                    "lat": -1.2920, "lng": 36.8219,
                                                    "business_id": biz["business_id"]}), 201)
        s.shop_id = shop["id"]
        inv = ok(owner.req("POST", f"/businesses/{biz['business_id']}/invitations",
                           json={"invitee_user_uuid": s.people["manager"]["sub"], "role": "manager"}), 201)
        ok(manager.req("POST", f"/me/invitations/{inv['invitation_id']}/accept"), 201)
        item = ok(owner.req("POST", f"/shops/{s.shop_id}/catalogue/items",
                            json={"title": "Synthetic item XS", "price_cents": 2500, "stock_qty": 1000}), 201)
        ok(owner.req("POST", f"/shops/{s.shop_id}/catalogue/items/{item['id']}/publish"))
        s.item_id = item["id"]
        s.sales: list[dict] = []
        yield s
    finally:
        try:
            if out is not None:
                METRICS["processes"] = list(s.records.values())
                METRICS["process_history"] = s.history
                METRICS["ports"] = s.ports
                METRICS["stack_seconds"] = round(time.time() - started, 1)
                METRICS["receipt_outbox_settings"] = {k: v for k, v in s.denv.items() if k.startswith("RECEIPT_")}
                out.mkdir(parents=True, exist_ok=True)
                try:
                    METRICS["proxy_log"] = s.ctl("GET", "/log")
                except Exception as exc:                         # noqa: BLE001
                    METRICS["proxy_log"] = f"unavailable: {exc}"
                (out / "receipt-cross-service.json").write_text(json.dumps(METRICS, indent=1, default=str))
        finally:
            s.close(out)


# ----------------------------------------------------------------- the sale -------------------------------------------

def sell(s: Stack, customer: str, quantity: int = 1) -> dict:
    who = C(s, s.people[customer])
    ok(who.req("PUT", f"/shops/{s.shop_id}/basket/items",
               json={"listing_id": s.item_id, "variant_id": None, "quantity": quantity}))
    order = ok(who.req("POST", f"/shops/{s.shop_id}/basket/checkout", json={"fulfilment_method": "collection"},
                       key="k-" + uuid.uuid4().hex), 201)
    paid = ok(C(s, s.people["manager"]).req("POST", f"/shops/{s.shop_id}/shop-orders/{order['id']}/payments/cash",
                                            json={"amount_cents": order["total_cents"]}, key="k-" + uuid.uuid4().hex),
              201)
    sale = {"customer": customer, "order": order, "receipt": paid["receipt"], "event_id": f"shop_order:{paid['receipt']['id']}",
            "link": f"/trade/orders/{order['id']}"}
    s.sales.append(sale)
    return sale


def attempts(s: Stack, eid: str | None = None) -> dict[str, dict[int, list[tuple]]]:
    rows = s.q("SELECT outbox_id, attempt, channel, status, failure_code FROM receipt_delivery_attempts "
               + ("WHERE outbox_id = :e " if eid else "") + "ORDER BY outbox_id, attempt, channel",
               **({"e": eid} if eid else {}))
    out: dict[str, dict[int, list[tuple]]] = {}
    for oid, att, ch, st, fc in rows:
        out.setdefault(oid, {}).setdefault(int(att), []).append((ch, st, fc))
    return out


def state_of(rows: dict[int, list[tuple]]) -> str:
    if any(ch == "in_app" and st in ("delivered", "duplicate") for a in rows.values() for ch, st, _f in a):
        return "delivered"
    return "failed" if len(rows) >= BOUND else "pending"


def align(eid: str, rows: dict[int, list[tuple]], log: list[dict]) -> dict:
    """Match Commerce's recorded attempts of ``eid`` to what the proxy saw. Every attempt is explained: a proxy fault
    with ITS failure code, a connection the proxy never saw (listener closed: ``refused`` — or Weespas down behind it),
    or a straight-through request; every request the proxy saw has its attempt. Returns the counts."""
    mine = [e for e in log if e["event_id"] == eid]
    j, out = 0, {"refused": 0, "faults": [], "spurious_timeouts": 0, "reached_consumer_before_last": False,
                 "upstream_down": 0}
    numbers = sorted(rows)
    assert numbers == list(range(1, len(numbers) + 1)), (eid, numbers)
    for n in numbers:
        att = rows[n]
        last = n == numbers[-1]
        entry = mine[j] if j < len(mine) else None
        if att[0][0] == "transport":
            assert len(att) == 1 and att[0][1] == "failed", (eid, att)
            code = att[0][2]
            if entry is not None and entry["fault"] != "ok" and FAULT_CODES[entry["fault"]] == code:
                out["faults"].append(entry["fault"])
                out["reached_consumer_before_last"] |= entry["forwarded"]
                j += 1
            elif entry is not None and entry["fault"] == "ok" and entry["upstream_status"] is None and code == "http-502":
                out["upstream_down"] += 1                        # Weespas was down: the proxy answered 502 for it
                j += 1
            elif entry is not None and entry["fault"] == "ok" and code == "timeout":
                out["spurious_timeouts"] += 1                    # a real timeout under load (forwarded: may be filed)
                out["reached_consumer_before_last"] = True
                j += 1
            else:
                assert code == "unreachable", (eid, n, att, entry)
                out["refused"] += 1                              # the proxy never saw it: the listener was closed
        else:
            assert entry is not None and entry["fault"] == "ok", (eid, n, att, entry)
            channels = {ch: (st, fc) for ch, st, fc in att}
            assert set(channels) == {"in_app", *EXTERNAL}, (eid, att)
            assert last, (eid, "an attempt after the delivery", rows)
            j += 1
    assert j == len(mine), (eid, "requests the proxy saw without a recorded attempt", mine[j:])
    return out


# ----------------------------------------------------------------- the tests ------------------------------------------

def test_1_default_deny_then_one_sale_end_to_end(stack):
    s = stack
    from . import owner_decision_support as ODS
    from .finance_support import TEST_AUTHORITY
    cust, other = s.people["cust-1"], s.people["cust-2"]
    manager = C(s, s.people["manager"])
    # default deny: no Owner decision recorded → the Manager's payment is refused, nothing written
    who = C(s, cust)
    ok(who.req("PUT", f"/shops/{s.shop_id}/basket/items", json={"listing_id": s.item_id, "variant_id": None,
                                                                "quantity": 2}))
    order = ok(who.req("POST", f"/shops/{s.shop_id}/basket/checkout", json={"fulfilment_method": "collection"},
                       key="k-" + uuid.uuid4().hex), 201)
    r = manager.req("POST", f"/shops/{s.shop_id}/shop-orders/{order['id']}/payments/cash",
                    json={"amount_cents": order["total_cents"]}, key="k-" + uuid.uuid4().hex)
    assert r.status_code == 403, r.text
    # the EXISTING test-only synthetic Owner authority, recorded in this disposable database under its synthetic key
    s.decision_id = ODS.pg_recorder(s.it.engine("owner"), s.it.test_owner)("financial_authority",
                                                                           ODS.text_of(TEST_AUTHORITY))
    # a request that the engine refuses (wrong amount) writes nothing
    r = manager.req("POST", f"/shops/{s.shop_id}/shop-orders/{order['id']}/payments/cash",
                    json={"amount_cents": order["total_cents"] + 1}, key="k-" + uuid.uuid4().hex)
    assert r.status_code == 422, r.text
    counts = lambda: s.q(                                            # noqa: E731
        "SELECT (SELECT count(*) FROM financial_records WHERE shop_order_id = :o), "
        "(SELECT count(*) FROM shop_receipts WHERE shop_order_id = :o), "
        "(SELECT count(*) FROM receipt_outbox x JOIN shop_receipts r ON r.id = x.receipt_id WHERE r.shop_order_id = :o)",
        o=order["id"])[0]
    assert counts() == (0, 0, 0)
    paid = ok(manager.req("POST", f"/shops/{s.shop_id}/shop-orders/{order['id']}/payments/cash",
                          json={"amount_cents": order["total_cents"]}, key="k-" + uuid.uuid4().hex), 201)
    receipt = paid["receipt"]
    sale = {"customer": "cust-1", "order": order, "receipt": receipt, "event_id": f"shop_order:{receipt['id']}",
            "link": f"/trade/orders/{order['id']}"}
    s.sales.append(sale)
    eid = sale["event_id"]
    assert paid["record"]["actor_user_uuid"] == s.people["manager"]["sub"]
    assert counts() == (2, 1, 1)                                     # payment + settlement, receipt, ONE event
    (payload,) = s.q("SELECT payload FROM receipt_outbox WHERE id = :e", e=eid)[0]
    event = json.loads(payload)
    assert set(event) == {"event", "event_id", "receipt_kind", "receipt_id", "recipient_user_uuid", "shop_name",
                          "issued_at", "link"} and event["recipient_user_uuid"] == cust["sub"]
    assert_no_leak([payload], [(order, receipt)])

    # the dispatcher process delivers it through the proxy to the Weespas process
    wait_until(lambda: state_of(attempts(s, eid).get(eid, {})) == "delivered", 60, "the first delivery")
    assert attempts(s, eid)[eid] == {1: [("in_app", "delivered", None), ("push", "disabled", None),
                                         ("sms", "disabled", None), ("whatsapp", "disabled", None)]}
    roles = s.q("SELECT DISTINCT db_role FROM service_purpose_records WHERE purpose = 'sweeper' "
                "AND operation = 'receipt_outbox.dispatch'")
    assert roles == [(s.it.role("commerce_sweeper"),)], roles

    # the customer's inbox through Weespas's HTTP API: ONE notice; nobody else has it
    mine = inbox(s, cust)
    assert [(n["link"], n["title"]) for n in mine] == [(sale["link"], f"Your receipt from {s.shop_name}")]
    assert inbox(s, other) == []
    assert_no_leak([json.dumps(mine)], [(order, receipt)])
    # the receipt: its customer reads it; another customer does not; the Owner sees its delivery
    assert ok(who.req("GET", f"/me/shop-receipts/{receipt['id']}"))["id"] == receipt["id"]
    assert C(s, other).req("GET", f"/me/shop-receipts/{receipt['id']}").status_code == 404
    seen = ok(C(s, s.people["owner"]).req("GET", f"/shops/{s.shop_id}/shop-receipts/{receipt['id']}"))
    assert seen["delivery"]["state"] == "delivered" and seen["delivery"]["attempts"] == 1

    # duplicate delivery: the exact event again — 25 times through the proxy, 8 at once straight to Weespas
    hdr = {"X-Service-Secret": s.secret}
    for _ in range(25):
        a = ok(httpx.post(s.urls["proxy"] + "/internal/commerce/receipt-issued", json=event, headers=hdr, timeout=10))
        assert {c["channel"]: c["status"] for c in a["channels"]} == {"in_app": "duplicate", "push": "not_attempted",
                                                                       "sms": "not_attempted", "whatsapp": "not_attempted"}
    results: list = [None] * 8
    barrier = threading.Barrier(8)

    def replay(i):
        barrier.wait(timeout=30)
        results[i] = httpx.post(s.urls["weespas"] + "/internal/commerce/receipt-issued", json=event, headers=hdr,
                                timeout=30)
    threads = [threading.Thread(target=replay, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert all(r.status_code == 200 and r.json()["channels"][0]["status"] == "duplicate" for r in results)
    # a caller without Commerce's secret files nothing
    assert httpx.post(s.urls["weespas"] + "/internal/commerce/receipt-issued", json=event,
                      headers={"X-Service-Secret": "not-the-secret-0123456789abcdef"}, timeout=10).status_code == 401
    assert len(inbox(s, cust)) == 1
    assert s.wq("SELECT count(*) FROM notifications WHERE link = :l", l=sale["link"]) == [(1,)]
    METRICS["one_sale"] = {"default_deny_status": 403, "authority_decision_id": s.decision_id,
                           "refused_amount_status": 422, "records": 2, "receipts": 1, "events": 1,
                           "dispatch_attempts": 1, "replays_via_proxy": 25, "concurrent_replays": 8,
                           "notifications": 1, "dispatcher_db_role": roles[0][0]}


def test_2_over_one_hundred_injected_failures_across_many_sales_all_recover(stack):
    s = stack
    rng = random.Random(20261216)
    kinds = BEFORE + AFTER
    sales_n = 40
    # one script per new event (assigned the first time the proxy sees it): 2..4 faults; with at most 2 refused
    # attempts from the closed-listener window that stays inside the bound of 8
    scripts = [[rng.choice(kinds) for _ in range(rng.randint(2, 4))] for _ in range(sales_n)]
    s.ctl("POST", "/queue", {"scripts": scripts})
    started = time.time()
    sold = []
    for i in range(sales_n):
        if i == sales_n // 2:
            s.ctl("POST", "/refuse", {"seconds": 2.5})               # a real ECONNREFUSED window
        sold.append(sell(s, s.customers[i % 4], quantity=1 + i % 3))
    eids = [x["event_id"] for x in sold]

    def done():
        rec = attempts(s)
        return all(state_of(rec.get(e, {})) != "pending" for e in eids) and rec
    rec = wait_until(done, 600, "every event delivered or exhausted", step=1.0)
    elapsed = time.time() - started
    log = s.ctl("GET", "/log")
    stats = s.ctl("GET", "/stats")
    assert stats["queued_scripts"] == 0, "every script was assigned to an event"

    per_kind = {k: 0 for k in kinds}
    refused = spurious = duplicates = attempts_total = 0
    for x in sold:
        eid = x["event_id"]
        rows = rec[eid]
        assert state_of(rows) == "delivered", (eid, rows)
        assert len(rows) <= BOUND
        a = align(eid, rows, log)
        assert a["faults"] == stats["assigned"][eid], (eid, a["faults"], stats["assigned"][eid])
        for f in a["faults"]:
            per_kind[f] += 1
        refused += a["refused"]
        spurious += a["spurious_timeouts"]
        attempts_total += len(rows)
        last = {ch: st for ch, st, _f in rows[max(rows)]}
        expected = "duplicate" if a["reached_consumer_before_last"] else "delivered"
        assert last["in_app"] == expected, (eid, rows, a)
        assert {c: last[c] for c in EXTERNAL} == {c: ("not_attempted" if expected == "duplicate" else "disabled")
                                                   for c in EXTERNAL}
        duplicates += expected == "duplicate"
    injected = sum(per_kind.values()) + refused
    assert injected >= 100, injected
    assert refused >= 1, "the closed-listener window produced no refused connection"

    # exactly ONE notice per sale, each in its own customer's inbox (Weespas HTTP API), nothing disclosed
    links_by_customer: dict[str, list[str]] = {c: [] for c in s.customers}
    for x in s.sales:
        links_by_customer[x["customer"]].append(x["link"])
    seen_notices = 0
    for c in s.customers:
        got = inbox(s, s.people[c])
        seen_notices += len(got)
        assert sorted(n["link"] for n in got) == sorted(links_by_customer[c]), c
        assert all(n["title"] == f"Your receipt from {s.shop_name}" for n in got)
        assert_no_leak([json.dumps(got)], [(x["order"], x["receipt"]) for x in s.sales])
    assert_no_leak([e.get("body", "") for e in log], [(x["order"], x["receipt"]) for x in s.sales])
    METRICS["over_100_failures"] = {
        "sales": sales_n, "events": len(eids), "injected_failures_total": injected,
        "injected_by_kind": {**per_kind, "refused (listener closed)": refused},
        "spurious_timeouts_under_load": spurious, "dispatch_attempts": attempts_total,
        "requests_seen_by_proxy": len([e for e in log if e["event_id"] in set(eids)]),
        "deliveries_answered_duplicate": duplicates, "notifications_in_customer_inboxes": seen_notices,
        "attempt_bound": BOUND, "max_attempts_used": max(len(rec[e]) for e in eids), "seconds_to_drain": round(elapsed, 1)}
    _say(f"over_100_failures {json.dumps(METRICS['over_100_failures'])}")


def test_3_dispatcher_killed_and_weespas_down_then_recovery(stack):
    s = stack
    for name in ("dispatcher-1", "dispatcher-2"):
        s.stop(name, signal.SIGKILL)                                 # no graceful end: killed mid-loop
    sold = [sell(s, s.customers[i % 4]) for i in range(6)]          # sales commit while no dispatcher runs
    eids = [x["event_id"] for x in sold]
    time.sleep(3)
    assert all(not attempts(s, e) for e in eids), "no dispatcher ran: no attempt"
    s.stop("weespas")
    # Weespas is Commerce's session authority: while it is down Commerce takes no authenticated request (fail closed)
    closed = C(s, s.people["cust-1"]).req("GET", "/me/shop-receipts").status_code
    assert closed == 503, closed
    s.start_dispatchers()
    # each event meets Weespas DOWN behind the proxy (the proxy answers 502 for it) at least once …
    wait_until(lambda: all(attempts(s, e) for e in eids), 60, "a failed attempt per event while Weespas is down")
    s.restart("weespas")
    s.wait_http("weespas", f"{s.urls['weespas']}/health")
    rec = wait_until(lambda: (lambda r: all(state_of(r.get(e, {})) == "delivered" for e in eids) and r)(attempts(s)),
                     180, "recovery after the restarts", step=1.0)
    log = s.ctl("GET", "/log")
    down = 0
    for e in eids:
        a = align(e, rec[e], log)
        down += a["upstream_down"] + a["refused"]
        assert len(rec[e]) <= BOUND
    assert down >= len(eids)
    for e, x in zip(eids, sold):
        assert s.wq("SELECT count(*) FROM notifications WHERE link = :l", l=x["link"]) == [(1,)]
    METRICS["process_failures"] = {"sales": len(sold), "dispatchers_killed": 2, "weespas_restarted": 1,
                                   "commerce_status_while_authority_down": closed,
                                   "failed_attempts_while_weespas_down": down,
                                   "delivered_after_recovery": len(eids)}


def test_4_an_undeliverable_event_ends_failed_after_the_bound_and_is_never_retried(stack):
    s = stack
    s.ctl("POST", "/queue", {"scripts": [[BEFORE[i % 4] for i in range(BOUND + 4)]]})
    x = sell(s, "cust-3")
    eid = x["event_id"]
    rows = wait_until(lambda: (lambda r: len(r) >= BOUND and r)(attempts(s, eid).get(eid, {})), 120,
                      "the attempt bound")
    assert state_of(rows) == "failed" and len(rows) == BOUND
    seen_before = len([e for e in s.ctl("GET", "/log") if e["event_id"] == eid])
    time.sleep(6)                                                   # several dispatcher intervals (and backoffs)
    assert len(attempts(s, eid)[eid]) == BOUND
    assert len([e for e in s.ctl("GET", "/log") if e["event_id"] == eid]) == seen_before
    a = align(eid, attempts(s, eid)[eid], s.ctl("GET", "/log"))
    assert not a["reached_consumer_before_last"]
    assert s.wq("SELECT count(*) FROM notifications WHERE link = :l", l=x["link"]) == [(0,)]
    assert x["link"] not in [n["link"] for n in inbox(s, s.people["cust-3"])]
    # the operator's status command — its own process, on the sweeper credential
    r = subprocess.run([COMMERCE_PYTHON, "-m", "PE.commerce.services.receipt_outbox", "--status"],
                       env={**s.base_env(), **s.denv}, cwd=s.dcwd, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    backlog = json.loads(r.stdout.strip().splitlines()[-1])
    assert backlog["failed"] == 1 and backlog["pending"] == 0, backlog
    # the receipt does not depend on the notice: the customer still reads it; the Owner sees the failure
    assert ok(C(s, s.people["cust-3"]).req("GET", f"/me/shop-receipts/{x['receipt']['id']}"))["id"] == x["receipt"]["id"]
    seen = ok(C(s, s.people["owner"]).req("GET", f"/shops/{s.shop_id}/shop-receipts/{x['receipt']['id']}"))
    assert seen["delivery"]["state"] == "failed" and seen["delivery"]["attempts"] == BOUND
    METRICS["terminal_failure"] = {"events": 1, "attempts": BOUND, "faults": a["faults"], "refused": a["refused"],
                                   "attempts_after_exhaustion": 0, "notifications": 0, "status_command": backlog}


def test_5_totals_one_receipt_and_at_most_one_notice_per_sale_nothing_external(stack):
    s = stack
    orders = [x["order"]["id"] for x in s.sales]
    per_order = dict(s.q("SELECT shop_order_id, count(*) FROM shop_receipts GROUP BY shop_order_id"))
    assert sorted(per_order) == sorted(orders) and set(per_order.values()) == {1}
    receipts = s.q("SELECT count(*) FROM shop_receipts")[0][0]
    events = s.q("SELECT count(*) FROM receipt_outbox")[0][0]
    assert receipts == events == len(s.sales)
    rec = attempts(s)
    states = {x["event_id"]: state_of(rec.get(x["event_id"], {})) for x in s.sales}
    by_status = dict(s.q("SELECT channel || ':' || status, count(*) FROM receipt_delivery_attempts GROUP BY 1"))
    by_code = dict(s.q("SELECT failure_code, count(*) FROM receipt_delivery_attempts WHERE failure_code IS NOT NULL "
                       "GROUP BY 1"))
    attempts_n = s.q("SELECT count(DISTINCT (outbox_id, attempt)) FROM receipt_delivery_attempts")[0][0]
    # every external channel: disabled (first delivery) or not_attempted (a duplicate) — never sent
    ext = s.q("SELECT DISTINCT status FROM receipt_delivery_attempts WHERE channel IN ('push', 'sms', 'whatsapp')")
    assert {r[0] for r in ext} <= {"disabled", "not_attempted"}, ext
    notices = dict(s.wq("SELECT link, count(*) FROM notifications WHERE kind = 'commerce_receipt' GROUP BY link"))
    for x in s.sales:
        want = 1 if states[x["event_id"]] == "delivered" else 0
        assert notices.get(x["link"], 0) == want, (x["link"], notices.get(x["link"]), states[x["event_id"]])
    assert sum(notices.values()) == sum(1 for v in states.values() if v == "delivered")
    # 0 eTIMS: disabled (ETIMS_ENABLED=false; true refuses the start); no statutory reference was ever written
    assert s.q("SELECT count(*) FROM receipt_statutory_references") == [(0,)]
    # 0 external messages: the test SMS outbox holds the sign-up codes only (one per person), nothing about a receipt
    lines = [json.loads(x) for x in s.outbox.read_text().splitlines() if x.strip()]
    assert len(lines) == len(s.people) and all(set(x) >= {"to", "code"} for x in lines)
    assert not any("receipt" in json.dumps(x).lower() for x in lines)
    for name in ("weespas", "commerce", "dispatcher-1", "dispatcher-2"):
        log = s.log_tail(name, 10 ** 7)
        assert "Traceback" not in log, f"{name} logged a traceback:\n{log[-3000:]}"
    proxy = s.ctl("GET", "/stats")
    METRICS["totals"] = {
        "sales": len(s.sales), "receipts": receipts, "outbox_events": events,
        "events_by_state": {k: sum(1 for v in states.values() if v == k) for k in ("delivered", "failed", "pending")},
        "delivery_attempts": attempts_n, "attempt_rows_by_channel_status": by_status,
        "attempt_rows_by_failure_code": by_code, "inbox_notifications": sum(notices.values()),
        "max_notifications_per_sale": max(notices.values()) if notices else 0,
        "deliveries_answered_duplicate": by_status.get("in_app:duplicate", 0),
        "proxy_requests": proxy["requests"], "proxy_by_fault": proxy["by_fault"], "proxy_refusals": proxy["refusals"],
        "etims_calls": 0, "etims_statutory_references": 0, "external_messages": 0,
        "sms_test_outbox_lines": len(lines), "sms_test_outbox_signup_codes": len(lines),
        "network": s.isolation}
    METRICS["authority"] = {"kind": "TEST-ONLY synthetic Owner decision (tests/finance_support.py TEST_AUTHORITY)",
                            "decision_id": getattr(s, "decision_id", None), "owner_kid": s.it.test_owner.kid}
    _say(f"totals {json.dumps(METRICS['totals'], default=str)}")


# ----------------------------------------------------------------- consent and channel safety -------------------------

PUSH_TITLE = "Receipt from {shop}"                 # weespas/services/receipt_channels.py TEMPLATES["push"]


def set_push_consent(s: Stack, customer: str, value: bool) -> None:
    """The customer records (or withdraws) the push preference through the REAL Weespas profile API — the route the
    profile screen uses (weespas-frontend PreferencesPanel → PATCH /auth/me)."""
    person = s.people[customer]
    got = ok(httpx.patch(f"{s.urls['weespas']}{API}/auth/me", json={"notify_push": value},
                         headers={"Authorization": f"Bearer {person['weespas']}"}, timeout=30))
    assert got["notify_push"] is value, got
    assert s.wq("SELECT notify_push FROM users WHERE id = :u", u=person["sub"]) == [(value,)]


def delivered_rows(s: Stack, sale: dict) -> dict[int, list[tuple]]:
    eid = sale["event_id"]
    wait_until(lambda: state_of(attempts(s, eid).get(eid, {})) == "delivered", 90, f"the delivery of {eid}")
    return attempts(s, eid)[eid]


def handovers(s: Stack, sale: dict | None = None) -> list[tuple]:
    return [(e["channel"], e["recipient"], e["outcome"]) for e in s.fake_log()
            if sale is None or e["event_id"] == sale["event_id"]]


def notices(s: Stack, sale: dict) -> int:
    return s.wq("SELECT count(*) FROM notifications WHERE link = :l", l=sale["link"])[0][0]


def test_6_consent_and_channel_safety_with_a_fake_external_adapter(stack):
    """External channels ENABLED (push, SMS, WhatsApp; precedence ``first_success`` = try the next channel when one
    does not deliver) with a FAKE provider behind each. What decides is the customer's recorded consent."""
    s = stack
    shop = s.shop_name
    no, yes = s.people["cust-1"], s.people["cust-2"]
    first_consent_sale = len(s.sales)
    in_app, none_ext = ("in_app", "delivered", None), [(c, "no_consent", None) for c in ("sms", "whatsapp")]
    # as recorded at sign-up: nobody has given the push preference; a telephone number IS on file for everybody
    assert s.wq("SELECT count(*) FROM users WHERE notify_push") == [(0,)]
    assert s.wq("SELECT count(*) FROM users WHERE phone IS NULL OR phone = ''") == [(0,)]
    s.start_fake_channels()
    s.relaunch_weespas(channels={"push": True, "sms": True, "whatsapp": True}, mode="first_success")
    set_push_consent(s, "cust-2", True)                               # ONE customer consents to push

    # (a) NO CONSENT: every channel enabled, a provider behind each, a phone number on file — and nothing is handed
    #     over for the customer who gave no consent: no push, and no fallback to SMS or WhatsApp
    a = sell(s, "cust-1")
    assert delivered_rows(s, a) == {1: [in_app, ("push", "no_consent", None), *none_ext]}
    assert handovers(s) == [] and notices(s, a) == 1

    # (b) CONSENT RECORDED: push is used — once, to that customer, the preview only — and still no SMS / WhatsApp
    b = sell(s, "cust-2")
    assert delivered_rows(s, b) == {1: [in_app, ("push", "delivered", None), *none_ext]}
    assert handovers(s) == [("push", yes["sub"], "accepted")]
    (entry,) = [e for e in s.fake_log() if e["event_id"] == b["event_id"]]
    assert entry["title"] == PUSH_TITLE.format(shop=shop) and shop not in entry["body"]
    assert_no_leak([json.dumps(entry)], [(b["order"], b["receipt"])])
    assert notices(s, b) == 1

    # (c) RETRIES: the answer of the delivery that pushed is LOST, the next attempt meets a 503, the third is answered
    #     ``duplicate`` — the message was handed over ONCE, the inbox holds ONE notice
    s.ctl("POST", "/queue", {"scripts": [["lost", "503"]]})
    c = sell(s, "cust-2")
    rows = delivered_rows(s, c)
    assert rows[max(rows)] == [("in_app", "duplicate", None)] + [(x, "not_attempted", None) for x in EXTERNAL], rows
    aligned = align(c["event_id"], rows, s.ctl("GET", "/log"))
    assert aligned["faults"] == ["lost", "503"] and aligned["reached_consumer_before_last"], aligned
    assert handovers(s, c) == [("push", yes["sub"], "accepted")] and notices(s, c) == 1
    s.lost_answer_event = c["event_id"]

    # (d) CHANNEL UNAVAILABLE / REFUSING / DOWN: push fails with a code; SMS and WhatsApp — enabled, next in the
    #     precedence, a provider behind each — are NOT used instead (no consent for them); the notice is in the inbox;
    #     the event is delivered and never tried again (no second hand-over)
    outcomes = {}
    for mode, code, outcome in (("unavailable", "provider-error", "unavailable"),
                                ("refuse", "provider-refused", "refused")):
        s.fake("POST", "/mode", {"channel": "push", "mode": mode})
        d = sell(s, "cust-2")
        assert delivered_rows(s, d) == {1: [in_app, ("push", "failed", code), *none_ext]}, mode
        assert handovers(s, d) == [("push", yes["sub"], outcome)] and notices(s, d) == 1
        outcomes[mode] = (d, code)
    s.fake("POST", "/mode", {"channel": "push", "mode": "accept"})
    before_down = len(s.fake_log())
    s.stop_fake_channels()                                           # the provider process is not there at all
    down = sell(s, "cust-2")
    assert delivered_rows(s, down) == {1: [in_app, ("push", "failed", "provider-error"), *none_ext]}
    s.start_fake_channels()
    time.sleep(5)                                                    # several dispatcher intervals and backoffs
    for d in (outcomes["unavailable"][0], outcomes["refuse"][0], down):
        assert len(attempts(s, d["event_id"])[d["event_id"]]) == 1, "a failed external channel is not retried"
    assert len(s.fake_log()) == before_down and handovers(s, down) == []
    assert not [e for e in s.fake_log() if e["channel"] != "push"], "SMS / WhatsApp were never handed anything"

    # (e) WITHDRAWAL: the customer withdraws the preference — the next receipt is not pushed
    set_push_consent(s, "cust-2", False)
    e = sell(s, "cust-2")
    assert delivered_rows(s, e) == {1: [in_app, ("push", "no_consent", None), *none_ext]}
    assert handovers(s, e) == [] and len(s.fake_log()) == before_down and notices(s, e) == 1
    #     … and consent is the customer's own: another customer's grant changes nothing for this one
    set_push_consent(s, "cust-3", True)
    e2 = sell(s, "cust-2")
    assert delivered_rows(s, e2) == {1: [in_app, ("push", "no_consent", None), *none_ext]}
    assert handovers(s, e2) == []

    # (f) CHANNEL DENIED BY CONFIGURATION: push disabled, SMS and WhatsApp enabled with providers; the customer who
    #     consented to PUSH gets no push (disabled) — and no SMS / WhatsApp in its place
    s.relaunch_weespas(channels={"push": False, "sms": True, "whatsapp": True}, mode="first_success")
    f = sell(s, "cust-3")
    assert delivered_rows(s, f) == {1: [in_app, ("push", "disabled", None), *none_ext]}
    assert handovers(s, f) == [] and len(s.fake_log()) == before_down and notices(s, f) == 1

    # (g) back to the configuration in force (every external channel disabled, the plain application, no provider):
    #     the consenting customer's receipt goes to the inbox only
    s.relaunch_weespas(channels=None)
    g = sell(s, "cust-3")
    assert delivered_rows(s, g) == {1: [in_app] + [(x, "disabled", None) for x in EXTERNAL]}
    assert handovers(s, g) == [] and notices(s, g) == 1
    set_push_consent(s, "cust-3", False)                             # leave no preference behind

    s.consent_sales = s.sales[first_consent_sale:]
    log = s.fake_log()
    METRICS["consent_and_channels"] = {
        "sales": len(s.consent_sales),
        "scenarios": {"no_consent": "in_app only; 0 hand-overs", "consent": "1 push hand-over (fake)",
                      "retry_after_lost_answer": "1 hand-over over 3 attempts; in_app duplicate",
                      "provider_unavailable": "push failed provider-error; no fallback",
                      "provider_refused": "push failed provider-refused; no fallback",
                      "provider_down": "push failed provider-error; no fallback; no retry",
                      "withdrawn": "push no_consent; 0 hand-overs",
                      "channel_disabled_by_configuration": "push disabled; no fallback",
                      "as_shipped": "push/sms/whatsapp disabled"},
        "fake_handover_attempts": len(log),
        "fake_handovers_by_channel_outcome": {k: sum(1 for x in log if f"{x['channel']}:{x['outcome']}" == k)
                                              for k in sorted({f"{x['channel']}:{x['outcome']}" for x in log})},
        "sms_handovers": 0, "whatsapp_handovers": 0, "handovers_without_recorded_consent": 0,
        "real_external_messages": 0, "fake_channels_log": log}
    _say(f"consent_and_channels {json.dumps({k: v for k, v in METRICS['consent_and_channels'].items() if k != 'fake_channels_log'})}")


def test_7_the_whole_journey_one_receipt_per_sale_at_most_one_notice_and_one_handover_nothing_real(stack):
    """Commerce sale → financial records → receipt → transactional outbox → dispatcher → Weespas inbox (+ the fake
    channel), over EVERY sale of the run (tests 1–6)."""
    s = stack
    assert getattr(s, "consent_sales", None), "test 6 did not run"
    orders = [x["order"]["id"] for x in s.sales]
    # every sale: one payment + one settlement, ONE receipt, ONE outbox event — nothing else was ever issued
    per_order = dict(s.q("SELECT shop_order_id, count(*) FROM shop_receipts GROUP BY shop_order_id"))
    assert sorted(per_order) == sorted(orders) and set(per_order.values()) == {1}
    kinds = dict(s.q("SELECT record_type, count(*) FROM financial_records GROUP BY 1"))
    assert kinds == {"payment": len(s.sales), "settlement": len(s.sales)}, kinds
    events = dict(s.q("SELECT receipt_id, count(*) FROM receipt_outbox GROUP BY 1"))
    assert sorted(events) == sorted(x["receipt"]["id"] for x in s.sales) and set(events.values()) == {1}
    # at most one notice per receipt: exactly one for a delivered event, none for the deliberately undeliverable one
    rec = attempts(s)
    states = {x["event_id"]: state_of(rec.get(x["event_id"], {})) for x in s.sales}
    assert set(states.values()) <= {"delivered", "failed"} and list(states.values()).count("failed") == 1, states
    notice_counts = dict(s.wq("SELECT link, count(*) FROM notifications WHERE kind = 'commerce_receipt' GROUP BY link"))
    for x in s.sales:
        assert notice_counts.get(x["link"], 0) == (1 if states[x["event_id"]] == "delivered" else 0), x["link"]
    assert sum(notice_counts.values()) == len(s.sales) - 1 and max(notice_counts.values()) == 1
    # the external channels, as COMMERCE recorded them and as the FAKE adapter saw them — the two ledgers agree
    log = s.fake_log()
    consent_events = {x["event_id"] for x in s.consent_sales}
    ext = s.q("SELECT outbox_id, channel, status, failure_code FROM receipt_delivery_attempts "
              "WHERE channel IN ('push', 'sms', 'whatsapp')")
    outside = {(st) for e, _c, st, _f in ext if e not in consent_events}
    assert outside <= {"disabled", "not_attempted"}, outside          # tests 1–5: no external channel was in force
    assert {st for _e, ch, st, _f in ext if ch in ("sms", "whatsapp")} <= {"disabled", "no_consent", "not_attempted"}
    pushed = sorted(e for e, ch, st, _f in ext if ch == "push" and st == "delivered")
    accepted = sorted(x["event_id"] for x in log if x["outcome"] == "accepted")
    # Commerce records a push ``delivered`` exactly when it RECEIVED the answer of the delivery that pushed. The one
    # hand-over it has no ``delivered`` row for is scenario (c): the answer of that delivery was lost, and the retry
    # was answered ``duplicate`` / ``not_attempted`` (the message is not handed over again; Commerce's record of the
    # external channel under-reports it — never over-reports, never a second message)
    assert len(set(accepted)) == len(accepted) and set(pushed) <= set(accepted), (pushed, accepted)
    assert set(accepted) - set(pushed) == {s.lost_answer_event}, (pushed, accepted)
    failed = sorted(e for e, ch, st, _f in ext if ch == "push" and st == "failed")
    assert len(failed) == 3 and sorted(x["event_id"] for x in log if x["outcome"] != "accepted") == sorted(
        set(failed) & {x["event_id"] for x in log})                   # (the "down" one never reached a provider)
    per_event = {}
    for x in log:
        per_event[x["event_id"]] = per_event.get(x["event_id"], 0) + 1
    assert set(per_event) <= consent_events and set(per_event.values()) <= {1}, "at most ONE hand-over per receipt"
    assert {x["channel"] for x in log} <= {"push"} and {x["recipient"] for x in log} <= {s.people["cust-2"]["sub"]}
    assert_no_leak([json.dumps(x) for x in log], [(x["order"], x["receipt"]) for x in s.sales])
    # nothing real: no eTIMS reference, no rail reference, the test SMS outbox holds the sign-up codes only
    assert s.q("SELECT count(*) FROM receipt_statutory_references") == [(0,)]
    assert s.q("SELECT count(*) FROM financial_records WHERE method <> 'cash' OR rail_ref IS NOT NULL") == [(0,)]
    lines = [json.loads(x) for x in s.outbox.read_text().splitlines() if x.strip()]
    assert len(lines) == len(s.people) and all(set(x) >= {"to", "code"} for x in lines)
    assert not any("receipt" in json.dumps(x).lower() for x in lines)
    for name in ("weespas", "commerce", "dispatcher-1", "dispatcher-2", "fake-channels"):
        text_ = s.log_tail(name, 10 ** 7)
        assert "Traceback" not in text_, f"{name} logged a traceback:\n{text_[-3000:]}"
    # the network: under ci/test-receipt-cross-service.sh the namespace has loopback ONLY — no request could leave
    isolation = _network_isolated()
    if _EXPECT_ISOLATED:
        assert isolation["isolated"] and "connected" not in isolation["external_probe"], isolation
        assert s.isolation["isolated"], s.isolation
    METRICS["journey"] = {
        "sales": len(s.sales), "payments": kinds["payment"], "settlements": kinds["settlement"],
        "receipts": len(per_order), "outbox_events": len(events),
        "events_by_state": {k: list(states.values()).count(k) for k in ("delivered", "failed", "pending")},
        "inbox_notifications": sum(notice_counts.values()), "max_notifications_per_receipt": max(notice_counts.values()),
        "fake_handovers_accepted": len(accepted), "max_handovers_per_receipt": max(per_event.values(), default=0),
        "commerce_push_delivered_rows": len(pushed), "handovers_whose_answer_was_lost": 1,
        "sms_or_whatsapp_handovers": 0,
        "etims_statutory_references": 0, "rail_references": 0, "real_external_messages": 0,
        "sms_test_outbox_lines": len(lines), "network": isolation, "isolation_asserted": _EXPECT_ISOLATED}
    _say(f"journey {json.dumps(METRICS['journey'], default=str)}")
