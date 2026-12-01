#!/usr/bin/env python3
"""End-to-end: a committed Weespas revocation is refused by Weespas, commerce and InSAR at
once — whatever Redis holds, with Redis gone, with services restarted, with the authority's
database down (then everything fails CLOSED), and against an un-upgraded (pre-M3) commerce.

Starts a THROWAWAY stack on private ports — nothing here touches a developer's database,
Redis or SMS provider:

  * redis-server             OTP / rate limits / SSE bus; and the pre-M3 enforcement store
                             (db 5), which this run fills with stale "active" state on purpose
  * PostgreSQL "auth"        Weespas' database — the session authority
  * PostgreSQL "app"         commerce's database (PostGIS), separate so an authority outage is
                             not also a commerce-database outage
  * weespas   (uvicorn)      APP_ENV=test, codes delivered to a test outbox file
  * commerce  (uvicorn)      asks weespas /internal/auth/introspect on every request
  * InSAR     (uvicorn)      the same, demo.duckdb
  * commerce @ 5653671       (optional, --with-m2) the PREVIOUS release, from `git archive`,
                             reading the pre-M3 Redis store — to show the rollout fence

Everything goes through the real HTTP APIs. Protected endpoints probed:
  Weespas GET /api/v1/auth/me (+ /insar/verify)   commerce GET /api/v1/me/saves   InSAR GET /aois

  * weespas-b (uvicorn)      a second Weespas instance, and the dedicated authority process
  * authority (uvicorn)      (PE.weespas.authority_app): independent workers sharing only the DB

Usage (from the repo root; needs each service's .venv, redis-server, PostgreSQL ≥ 14 with
PostGIS, the dev RSA keypair in dev/keys, InSAR-Final-main/backend/data/demo.duckdb):

    weespas/.venv/bin/python dev/e2e/downstream_revocation_e2e.py [--with-m2]

--with-m2 is the only option (-h / --help prints this); anything else is refused, so a typo
cannot silently skip the rollout scenario. E2E_PORT_OFFSET=<n> shifts every port (two runs on
one machine); the run refuses to start if any port it needs is taken. E2E_KEEP_LOGS=<dir>
keeps the service logs.

Exit 0 when every check passes; non-zero otherwise.
"""
from __future__ import annotations

import base64
import concurrent.futures
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[2]
WITH_M2 = False   # set by main() from the command line
# E2E_PORT_OFFSET shifts every port, so two runs (e.g. two checkouts) can share a machine.
_PORT_OFFSET = int(os.environ.get("E2E_PORT_OFFSET", "0"))
PORTS = {k: v + _PORT_OFFSET for k, v in {
    "redis": 16595, "pg_auth": 15955, "pg_app": 15956, "weespas": 18950,
    "commerce": 18953, "insar": 18952, "commerce_m2": 18954,
    "weespas_b": 18955, "authority": 18956}.items()}
# Upper bounds for a fail-closed answer while the authority database is unreachable: Weespas'
# own routes make two bounded connection attempts (analytics write, then the decision; 2 s
# each), commerce / InSAR wait on one introspection (authority connect, 2 s).
WEESPAS_503_BOUND_S = 6.0
DOWNSTREAM_503_BOUND_S = 5.0
KEYS = REPO / "dev" / "keys"
PASSWORD = "correct-horse-battery-1"
COMMERCE_SECRET = secrets.token_urlsafe(32)
INSAR_SECRET = secrets.token_urlsafe(32)
W = f"http://127.0.0.1:{PORTS['weespas']}/api/v1"
C = f"http://127.0.0.1:{PORTS['commerce']}/api/v1"
C_M2 = f"http://127.0.0.1:{PORTS['commerce_m2']}/api/v1"
I = f"http://127.0.0.1:{PORTS['insar']}"

checks: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    checks.append((name, ok))
    print(f"  {'✓' if ok else '✗'} {name}{'' if ok else '  — ' + detail}", flush=True)


def note(text: str) -> None:
    print(f"    · {text}", flush=True)


def _pgbin() -> Path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from pgbin import pg_bin              # the server of this run (PE_PG_BIN), else the newest directory that holds a server
    return pg_bin()


def require_free(*names: str) -> None:
    """Refuse to run against a port something else holds — e.g. another run of this script. A
    child that fails to bind exits quietly, and every later probe would then be talking to
    the OTHER stack's Redis / services."""
    for name in names:
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # TIME_WAIT is fine
        try:
            s.bind(("127.0.0.1", PORTS[name]))
        except OSError:
            raise SystemExit(f"port {PORTS[name]} ({name}) is already in use — another run? "
                             "Set E2E_PORT_OFFSET to run beside it.")
        finally:
            s.close()


# ---- the stack ---------------------------------------------------------------------------------

class Stack:
    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="pe-m3-e2e-"))
        self.procs: dict[str, subprocess.Popen] = {}
        self.specs: dict[str, tuple] = {}
        self.pgbin = _pgbin()
        self.outbox = self.dir / "sms-outbox.jsonl"

    def spawn(self, name: str, argv, env: dict, cwd: Path) -> Path:
        log = self.dir / f"{name}.log"
        self.specs[name] = (argv, env, cwd)
        self.procs[name] = subprocess.Popen([str(a) for a in argv], env={**os.environ, **env}, cwd=cwd,
                                            stdout=log.open("a"), stderr=subprocess.STDOUT)
        return log

    def pg(self, name: str, port: int, action: str) -> None:
        data = self.dir / name
        if action == "init":
            subprocess.run([self.pgbin / "initdb", "-D", data, "-U", "e2e", "--auth=trust",
                            "-E", "UTF8", "--locale=C"], check=True, capture_output=True)
            (self.dir / f"{name}-s").mkdir()
            action = "start"
        if action == "start":
            subprocess.run([self.pgbin / "pg_ctl", "-D", data, "-w", "-l", self.dir / f"{name}.log", "-o",
                            f"-p {port} -c listen_addresses=127.0.0.1 -k {self.dir / (name + '-s')} "
                            f"-c fsync=off -c max_connections=200", "start"], check=True, capture_output=True)
        elif action == "stop":
            subprocess.run([self.pgbin / "pg_ctl", "-D", data, "-m", "immediate", "stop"], capture_output=True)

    def start(self) -> None:
        require_free(*(n for n in PORTS if WITH_M2 or n != "commerce_m2"))
        d = self.dir
        root = d / "root"
        root.mkdir()
        (root / "PE").symlink_to(REPO)
        self.redis_argv = ["redis-server", "--port", PORTS["redis"], "--bind", "127.0.0.1",
                           "--save", "", "--appendonly", "no", "--dir", d, "--dbfilename", "dump.rdb"]
        self.spawn("redis", self.redis_argv, {}, d)
        self.pg("pg_auth", PORTS["pg_auth"], "init")
        self.pg("pg_app", PORTS["pg_app"], "init")
        for port, db in ((PORTS["pg_auth"], "weespas"), (PORTS["pg_app"], "commerce"),
                         (PORTS["pg_app"], "commerce_m2")):
            subprocess.run([self.pgbin / "createdb", "-h", "127.0.0.1", "-p", str(port), "-U", "e2e", db], check=True)
        redis_url = f"redis://127.0.0.1:{PORTS['redis']}"
        self.redis_url = redis_url
        wenv = {
            "PYTHONPATH": str(root), "APP_ENV": "test", "SMS_PROVIDER": "test_outbox",
            "SMS_TEST_OUTBOX_PATH": str(self.outbox), "COOKIE_SECURE": "false",
            "DATABASE_URL": f"postgresql+psycopg2://e2e@127.0.0.1:{PORTS['pg_auth']}/weespas",
            "SECRET_KEY": secrets.token_urlsafe(48),
            "REDIS_URL": f"{redis_url}/0", "AUTH_EPOCH_REDIS_URL": f"{redis_url}/5",
            "CELERY_BROKER_URL": f"{redis_url}/1", "CELERY_RESULT_BACKEND": f"{redis_url}/1",
            "INSAR_JWT_PRIVATE_KEY_PATH": str(KEYS / "insar_jwt_private.pem"),
            "INSAR_JWT_PUBLIC_KEY_PATH": str(KEYS / "insar_jwt_public.pem"),
            "OTP_SEND_COOLDOWN_S": "1", "CONTACT_SSE_HEARTBEAT_S": "1",
            "COMMERCE_INTROSPECTION_SECRET": COMMERCE_SECRET, "INSAR_INTROSPECTION_SECRET": INSAR_SECRET,
        }
        self.wenv = wenv
        (d / "wcwd").mkdir()
        subprocess.run([REPO / "weespas/.venv/bin/python", "-c",
                        "import PE.weespas.main; from PE.weespas.core.database import create_tables; create_tables()"],
                       env={**os.environ, **wenv}, cwd=d / "wcwd", check=True, capture_output=True)
        self.spawn("weespas", [REPO / "weespas/.venv/bin/python", "-m", "uvicorn", "PE.weespas.main:app",
                               "--host", "127.0.0.1", "--port", PORTS["weespas"]], wenv, d / "wcwd")
        (d / "ccwd").mkdir()
        cenv = {
            "PYTHONPATH": str(root), "COMMERCE_ENV": "development",
            "DATABASE_URL": f"postgresql+psycopg2://e2e@127.0.0.1:{PORTS['pg_app']}/commerce",
            "COMMERCE_JWT_PUBLIC_KEY_PATH": str(KEYS / "insar_jwt_public.pem"), "REDIS_URL": f"{redis_url}/3",
            "WEESPAS_URL": f"http://127.0.0.1:{PORTS['weespas']}", "WEESPAS_INTROSPECTION_SECRET": COMMERCE_SECRET,
        }
        self.spawn("commerce", [REPO / "commerce/.venv/bin/python", "-m", "uvicorn", "PE.commerce.main:app",
                                "--host", "127.0.0.1", "--port", PORTS["commerce"]], cenv, d / "ccwd")
        backend = REPO / "InSAR-Final-main/backend"
        self.spawn("insar", [backend / ".venv/bin/python", "-m", "uvicorn", "app.main:app",
                             "--host", "127.0.0.1", "--port", PORTS["insar"]], {
            "INSAR_ENV": "development", "INSAR_JWT_PUBLIC_KEY_PATH": str(KEYS / "insar_jwt_public.pem"),
            "REDIS_URL": "", "INSAR_WEESPAS_URL": f"http://127.0.0.1:{PORTS['weespas']}",
            "INSAR_WEESPAS_INTROSPECTION_SECRET": INSAR_SECRET,
        }, backend)
        if WITH_M2:
            m2 = d / "m2"
            (m2 / "PE").mkdir(parents=True)
            tar = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", "5653671", "commerce"],
                                 check=True, capture_output=True).stdout
            (m2 / "src.tar").write_bytes(tar)
            with tarfile.open(m2 / "src.tar") as tf:
                tf.extractall(m2 / "PE")
            (d / "m2cwd").mkdir()
            self.spawn("commerce_m2", [REPO / "commerce/.venv/bin/python", "-m", "uvicorn", "PE.commerce.main:app",
                                       "--host", "127.0.0.1", "--port", PORTS["commerce_m2"]], {
                **cenv, "PYTHONPATH": str(m2), "COMMERCE_AUTH_EPOCH_REDIS_URL": f"{redis_url}/5",
                "DATABASE_URL": f"postgresql+psycopg2://e2e@127.0.0.1:{PORTS['pg_app']}/commerce_m2"}, d / "m2cwd")
        self.wait("weespas", f"http://127.0.0.1:{PORTS['weespas']}/health")
        # Started once the first instance is up (its startup schema work has run). Same
        # database and environment; nothing else in common with the first instance.
        self.spawn("weespas_b", [REPO / "weespas/.venv/bin/python", "-m", "uvicorn", "PE.weespas.main:app",
                                 "--host", "127.0.0.1", "--port", PORTS["weespas_b"]], wenv, d / "wcwd")
        self.spawn("authority", [REPO / "weespas/.venv/bin/python", "-m", "uvicorn",
                                 "PE.weespas.authority_app:app", "--host", "127.0.0.1",
                                 "--port", PORTS["authority"]], wenv, d / "wcwd")
        self.wait("commerce", f"http://127.0.0.1:{PORTS['commerce']}/health")
        self.wait("insar", f"{I}/health", tries=240)
        self.wait("weespas_b", f"http://127.0.0.1:{PORTS['weespas_b']}/health")
        self.wait("authority", f"http://127.0.0.1:{PORTS['authority']}/health")
        if WITH_M2:
            self.wait("commerce_m2", f"http://127.0.0.1:{PORTS['commerce_m2']}/health")
        for name, p in self.procs.items():   # each child really owns its port
            if p.poll() is not None:
                raise SystemExit(f"{name} exited at startup (code {p.returncode}); see {self.dir / name}.log")

    def wait(self, name: str, url: str, tries: int = 120) -> None:
        for _ in range(tries):
            try:
                if httpx.get(url, timeout=2).status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        sys.stderr.write(f"{name} did not come up at {url}\n{(self.dir / (name + '.log')).read_text()[-3000:]}\n")
        raise SystemExit(2)

    def restart(self, name: str, health: str) -> None:
        p = self.procs.pop(name)
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=20)
        require_free(name)
        self.spawn(name, *self.specs[name])
        self.wait(name, health, tries=240)

    # Redis
    def redis(self, db: int = 5):
        import redis
        return redis.Redis(port=PORTS["redis"], db=db, decode_responses=True, socket_timeout=2)

    def kill_redis(self) -> None:
        p = self.procs.pop("redis")
        p.kill()
        p.wait(timeout=10)

    def start_redis(self, from_snapshot: str | None = None) -> float:
        (self.dir / "dump.rdb").unlink(missing_ok=True)
        if from_snapshot:
            shutil.copy(self.dir / from_snapshot, self.dir / "dump.rdb")
        require_free("redis")
        t0 = time.monotonic()
        self.spawn("redis", self.redis_argv, {}, self.dir)
        for _ in range(200):
            try:
                if self.redis().ping():
                    took = time.monotonic() - t0
                    # Ours, not a server someone else started on this port in the meantime.
                    if self.redis().config_get("dir").get("dir") != str(self.dir):
                        raise SystemExit("the Redis answering on our port is not this run's")
                    return took
            except SystemExit:
                raise
            except Exception:
                time.sleep(0.02)
        raise RuntimeError("redis did not come back")

    def snapshot_redis(self, name: str) -> None:
        self.redis().save()
        shutil.copy(self.dir / "dump.rdb", self.dir / name)

    def stop(self) -> None:
        for p in self.procs.values():
            try:
                p.send_signal(signal.SIGCONT)
                p.send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass
        for p in self.procs.values():
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        self.pg("pg_auth", 0, "stop")
        self.pg("pg_app", 0, "stop")
        if os.environ.get("E2E_KEEP_LOGS"):
            for f in self.dir.glob("*.log"):
                shutil.copy(f, os.environ["E2E_KEEP_LOGS"])
        shutil.rmtree(self.dir, ignore_errors=True)


# ---- accounts and probes -----------------------------------------------------------------------

def bearer(t: str) -> dict:
    return {"Authorization": f"Bearer {t}"}


def code_for(stack: Stack, phone: str, seen: int) -> str:
    for _ in range(100):
        rows = [json.loads(l) for l in stack.outbox.read_text().splitlines() if l.strip()] \
            if stack.outbox.exists() else []
        hits = [r for r in rows if r.get("to") == phone]
        if len(hits) > seen:
            return hits[-1]["code"]
        time.sleep(0.1)
    raise AssertionError(f"no code for {phone}")


def codes_to(stack: Stack, phone: str) -> int:
    if not stack.outbox.exists():
        return 0
    return sum(1 for l in stack.outbox.read_text().splitlines() if l.strip() and json.loads(l).get("to") == phone)


def new_phone() -> str:
    return "+2547" + "".join(secrets.choice("0123456789") for _ in range(8))


def signup(stack: Stack, tag: str) -> dict:
    phone = new_phone()
    email = f"{tag}-{secrets.token_hex(4)}@revoke-e2e.example"
    r = httpx.post(f"{W}/auth/register", json={"name": f"E2E {tag}", "email": email,
                                               "phone": phone, "password": PASSWORD})
    assert r.status_code == 202, r.text
    done = httpx.post(f"{W}/auth/register/verify", json={
        "registration_id": r.json()["registration_id"], "otp": code_for(stack, phone, 0)})
    assert done.status_code == 201, done.text
    return {"token": done.json()["token"], "phone": phone, "password": PASSWORD, "email": email}


def sign_in(user: dict, agent: str) -> str:
    r = httpx.post(f"{W}/auth/login", json={"email": user["email"], "password": user["password"]},
                   headers={"User-Agent": agent})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def claims(token: str) -> dict:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def device(weespas_token: str) -> dict:
    """A device: its Weespas token and the commerce + InSAR tokens minted from it."""
    c = httpx.get(f"{W}/commerce/session-token", headers=bearer(weespas_token))
    i = httpx.get(f"{W}/insar/session-token", headers=bearer(weespas_token))
    assert c.status_code == 200 and i.status_code == 200, (c.text, i.text)
    return {"w": weespas_token, "c": c.json()["token"], "i": i.json()["token"],
            "sid": claims(weespas_token).get("sid"), "sub": claims(weespas_token)["sub"]}


def probe(dev: dict, timeout: float = 10.0) -> tuple:
    """(Weespas, commerce, InSAR) status for this device's tokens on a protected endpoint."""
    def get(url, tok):
        try:
            return httpx.get(url, headers=bearer(tok), timeout=timeout).status_code
        except httpx.HTTPError as exc:
            return type(exc).__name__
    return (get(f"{W}/auth/me", dev["w"]), get(f"{C}/me/saves", dev["c"]), get(f"{I}/aois", dev["i"]))


def timed_get(url: str, tok: str | None = None, timeout: float = 15.0) -> tuple:
    """(status or exception name, seconds, body or None). The client timeout is only a backstop
    well above every bound asserted on the returned duration — a slow answer is a failed check
    that says how slow, not an exception that ends the run."""
    t0 = time.monotonic()
    try:
        r = httpx.get(url, headers=bearer(tok) if tok else None, timeout=timeout)
    except httpx.HTTPError as exc:
        return type(exc).__name__, time.monotonic() - t0, None
    try:
        body = r.json()
    except ValueError:
        body = None
    return r.status_code, time.monotonic() - t0, body


def never_accepted(devs: list[dict], seconds: float = 2.0) -> tuple[bool, set]:
    """Probe repeatedly for a while: True iff no request was ever answered 200."""
    seen: set = set()
    deadline = time.time() + seconds
    while time.time() < deadline:
        for d in devs:
            seen.update(probe(d))
            seen.add(httpx.get(f"{W}/insar/verify", headers=bearer(d["i"])).status_code)
    return 200 not in seen, seen


def plant_pre_m3_state(stack: Stack, devs: list[dict]) -> None:
    """Exactly what the pre-M3 store held while these devices were signed in: their session
    marked "active", the account epoch, a valid checkpoint (60 s)."""
    r = stack.redis()
    for d in devs:
        r.set(f"pe:auth_session:{d['sid']}", "active", ex=3600)
        r.set(f"pe:auth_epoch:{d['sub']}", "0", ex=3600)
    r.set("pe:auth_store:checkpoint", "ok", px=60_000)


OK3 = (200, 200, 200)
DENIED3 = (401, 401, 401)


# ---- scenarios ---------------------------------------------------------------------------------

def scenario_device_revocation_and_stale_snapshot(stack: Stack, carol: dict, bob: dict) -> dict:
    print("\n[device revocation · pre-revocation Redis snapshot restored IMMEDIATELY]")
    a = device(carol["token"])
    b = device(sign_in(carol, "device-B"))
    c = device(sign_in(carol, "device-C"))
    check("three independent device sessions (distinct sid)", len({a["sid"], b["sid"], c["sid"]}) == 3)
    for k, d in (("A", a), ("B", b), ("C", c)):
        check(f"{k}: accepted by Weespas, commerce and InSAR", probe(d) == OK3, str(probe(d)))
    plant_pre_m3_state(stack, [a, b, c])
    stack.snapshot_redis("pre-revocation.rdb")
    note("snapshot taken: B's marker 'active', checkpoint 'ok' (TTL "
         f"{stack.redis().pttl('pe:auth_store:checkpoint')} ms)")

    t0 = time.monotonic()
    rv = httpx.delete(f"{W}/me/sessions/{b['sid']}", headers=bearer(a["w"]))
    check("B signed out from A: 200 'revoked' (no 202 / pending state exists)",
          rv.status_code == 200 and rv.json().get("status") == "revoked", f"{rv.status_code} {rv.text[:120]}")
    after = probe(b)
    check("B: refused by all three services on the very next request", after == DENIED3, str(after))

    stack.kill_redis()
    restore_s = stack.start_redis(from_snapshot="pre-revocation.rdb")
    elapsed = time.monotonic() - t0
    r = stack.redis()
    check(f"stale snapshot restored {elapsed:.2f}s after the revocation (Redis up in {restore_s:.2f}s), "
          "no waiting for any TTL / lease / worker",
          r.get(f"pe:auth_session:{b['sid']}") == "active" and r.get("pe:auth_store:checkpoint") == "ok"
          and r.pttl("pe:auth_store:checkpoint") > 0)
    after = probe(b)
    check("B after the restore: Weespas 401, commerce 401, InSAR 401", after == DENIED3, str(after))
    ok, seen = never_accepted([b])
    check("B: never accepted anywhere while the stale state sits in Redis (2 s of probing, + /insar/verify)",
          ok and seen <= {401}, str(seen))
    check("A and C (other devices) unaffected on all three", probe(a) == OK3 and probe(c) == OK3,
          f"{probe(a)} {probe(c)}")
    check("another account unaffected", probe(device(bob["token"])) == OK3)
    again = httpx.delete(f"{W}/me/sessions/{b['sid']}", headers=bearer(a["w"]))
    check("repeating the sign-out is safe (200, same answer)", again.status_code == 200 and again.json() == rv.json())
    return {"a": a, "b": b, "c": c}


def scenario_redis_down_and_restarts(stack: Stack, carol_devs: dict, carol: dict) -> None:
    print("\n[Redis unavailable · no worker exists · every service restarted · recovery]")
    a, b, c = carol_devs["a"], carol_devs["b"], carol_devs["c"]
    stack.kill_redis()
    note("redis-server killed (SIGKILL)")
    t0 = time.monotonic()
    rv = httpx.delete(f"{W}/me/sessions/{c['sid']}", headers=bearer(a["w"]), timeout=30)
    check(f"Redis down: signing C out answers 200 'revoked' promptly ({time.monotonic() - t0:.2f}s)",
          rv.status_code == 200 and rv.json()["status"] == "revoked", f"{rv.status_code} {rv.text[:100]}")
    check("Redis down: C refused by all three", probe(c) == DENIED3, str(probe(c)))
    check("Redis down: B still refused by all three", probe(b) == DENIED3, str(probe(b)))
    check("Redis down: A still accepted by all three (Redis is not in the decision)", probe(a) == OK3, str(probe(a)))
    st = httpx.get(f"http://127.0.0.1:{PORTS['weespas']}/health/authority")
    check("Redis down: Weespas /health/authority is 200 (the authority is the database)", st.status_code == 200, st.text[:150])

    for name, health in (("weespas", f"http://127.0.0.1:{PORTS['weespas']}/health"),
                         ("commerce", f"http://127.0.0.1:{PORTS['commerce']}/health"),
                         ("insar", f"{I}/health")):
        stack.restart(name, health)
    note("weespas, commerce and InSAR restarted (Redis still down)")
    check("after restarts: B and C refused, A accepted", probe(b) == DENIED3 and probe(c) == DENIED3
          and probe(a) == OK3, f"{probe(b)} {probe(c)} {probe(a)}")

    stack.start_redis()
    check("Redis back EMPTY: B and C refused, A accepted", probe(b) == DENIED3 and probe(c) == DENIED3
          and probe(a) == OK3)
    stack.kill_redis()
    stack.start_redis(from_snapshot="pre-revocation.rdb")
    check("Redis restored AGAIN from the pre-revocation snapshot: B and C refused, A accepted",
          probe(b) == DENIED3 and probe(c) == DENIED3 and probe(a) == OK3, f"{probe(b)} {probe(c)} {probe(a)}")
    ok, seen = never_accepted([b, c])
    check("recovery never reactivates B or C", ok, str(seen))
    check("B cannot mint new downstream tokens",
          httpx.get(f"{W}/commerce/session-token", headers=bearer(b["w"])).status_code == 401
          and httpx.get(f"{W}/insar/session-token", headers=bearer(b["w"])).status_code == 401)


def scenario_account_wide(stack: Stack, dave: dict, bob: dict) -> None:
    print("\n[account-wide sign-out · stale snapshot · Redis down · restarts]")
    d1 = device(dave["token"])
    d2 = device(sign_in(dave, "D2"))
    d3 = device(sign_in(dave, "D3"))
    check("D1, D2, D3 accepted by all three", all(probe(d) == OK3 for d in (d1, d2, d3)))
    plant_pre_m3_state(stack, [d1, d2, d3])
    stack.snapshot_redis("pre-signout.rdb")
    r = httpx.delete(f"{W}/me/sessions", headers=bearer(d1["w"]))
    check("D1 signs out every other device: 200 + fresh token", r.status_code == 200 and r.json().get("token"),
          r.text[:120])
    fresh = device(r.json()["token"])
    stack.kill_redis()
    stack.start_redis(from_snapshot="pre-signout.rdb")
    for k, d in (("D2", d2), ("D3", d3), ("D1 (its pre-sign-out tokens)", d1)):
        check(f"{k}: refused by all three right after the restore", probe(d) == DENIED3, str(probe(d)))
    check("D1's fresh token and freshly minted downstream tokens accepted", probe(fresh) == OK3, str(probe(fresh)))
    stack.kill_redis()
    check("Redis down: D2 / D3 refused, D1-fresh accepted",
          probe(d2) == DENIED3 and probe(d3) == DENIED3 and probe(fresh) == OK3)
    stack.restart("commerce", f"http://127.0.0.1:{PORTS['commerce']}/health")
    stack.restart("insar", f"{I}/health")
    check("after restarting commerce and InSAR: unchanged", probe(d2) == DENIED3 and probe(fresh) == OK3)
    stack.start_redis()
    check("bob (another account) unaffected throughout", probe(device(bob["token"])) == OK3)

    # The other account-wide revocations: phone change and password change.
    dave["token"] = fresh["w"]
    for label, revoke in (("phone change", lambda u: change_phone(stack, u)),
                          ("password change", change_password)):
        old = device(dave["token"])
        new_tok = revoke(dave)
        check(f"{label}: the earlier tokens refused by all three", probe(old) == DENIED3, str(probe(old)))
        fresh = device(new_tok)
        dave["token"] = new_tok
        check(f"{label}: the fresh token works on all three", probe(fresh) == OK3, str(probe(fresh)))


def change_phone(stack: Stack, user: dict) -> str:
    target = new_phone()
    seen = codes_to(stack, target)
    r = httpx.post(f"{W}/me/phone/start-change", headers=bearer(user["token"]),
                   json={"new_phone": target, "current_password": user["password"]})
    assert r.status_code == 200, r.text
    ok = httpx.post(f"{W}/me/phone/confirm", headers=bearer(user["token"]),
                    json={"otp": code_for(stack, target, seen)})
    assert ok.status_code == 200, ok.text
    user["phone"] = target
    return ok.json()["token"]


def change_password(user: dict) -> str:
    new_pw = "another-horse-battery-" + secrets.token_hex(2)
    r = httpx.post(f"{W}/auth/change-password", headers=bearer(user["token"]),
                   json={"old_password": user["password"], "new_password": new_pw})
    assert r.status_code == 200, r.text
    user["password"] = new_pw
    return r.json()["token"]


def outage_samples(live: dict, dead: dict, rounds: int) -> list[tuple]:
    """Weespas' own routes and commerce / InSAR, for a live and a revoked device, `rounds` times
    over: (label, status, seconds, body)."""
    samples = []
    for _ in range(rounds):
        for d in (live, dead):
            samples.append(("Weespas /auth/me", *timed_get(f"{W}/auth/me", d["w"])))
            samples.append(("Weespas /insar/verify", *timed_get(f"{W}/insar/verify", d["i"])))
            samples.append(("commerce", *timed_get(f"{C}/me/saves", d["c"])))
            samples.append(("InSAR", *timed_get(f"{I}/aois", d["i"])))
    return samples


def bounded_503s(samples: list[tuple], when: str) -> None:
    w = [s for s in samples if s[0].startswith("Weespas")]
    dn = [s for s in samples if not s[0].startswith("Weespas")]
    check(f"{len(samples)} requests {when}: every one 503, none 200, none hung "
          f"(Weespas ≤ {max(s[2] for s in w):.2f}s, commerce / InSAR ≤ {max(s[2] for s in dn):.2f}s; "
          f"bounds {WEESPAS_503_BOUND_S:.0f}s / {DOWNSTREAM_503_BOUND_S:.0f}s)",
          all(s[1] == 503 for s in samples) and all(s[2] < WEESPAS_503_BOUND_S for s in w)
          and all(s[2] < DOWNSTREAM_503_BOUND_S for s in dn),
          str(sorted({(s[0], s[1], round(s[2], 1)) for s in samples if s[1] != 503 or s[2] > 2.5})[:8]))


def scenario_authority_down(stack: Stack, live: dict, dead: dict) -> None:
    print("\n[fail closed: the authority's database stopped · Weespas frozen · authority under lock pressure]")
    stack.pg("pg_auth", PORTS["pg_auth"], "stop")
    note("PostgreSQL 'auth' (Weespas) stopped — commerce's own database still up")
    t0 = time.monotonic()
    pl, pd = probe(live), probe(dead)
    took = time.monotonic() - t0
    check(f"live device: 503 on all three, never 200 ({took:.2f}s for both probes)", pl == (503, 503, 503), str(pl))
    check("revoked device: 503 on all three, never 200", pd == (503, 503, 503), str(pd))
    # Repeatedly, for a while: the pool's dead connections are gone after the first requests,
    # and every later one must open a NEW connection to an unreachable primary. That is where
    # the request pool used to hang (no connect bound: ~130 s per attempt when SYNs go
    # unanswered) and this scenario stopped with a ReadTimeout.
    samples = outage_samples(live, dead, rounds=3)
    bounded_503s(samples, "over the outage")
    codes = {s[3].get("detail", {}).get("code") for s in samples
             if s[0] == "Weespas /auth/me" and isinstance(s[3], dict)}
    check("Weespas answers authorization_unavailable (not a sign-out: the client keeps the session)",
          codes == {"authorization_unavailable"}, str(codes))
    live_ok = [timed_get(u, timeout=5) for u in (f"http://127.0.0.1:{PORTS['weespas']}/health",
                                                 f"http://127.0.0.1:{PORTS['commerce']}/health", f"{I}/health")]
    check("liveness unaffected: /health 200 on all three, promptly",
          all(s == 200 and t < 1.0 for s, t, _ in live_ok), str([(s, round(t, 2)) for s, t, _ in live_ok]))
    ready = [timed_get(u) for u in (f"http://127.0.0.1:{PORTS['weespas']}/health/authority",
                                    f"http://127.0.0.1:{PORTS['commerce']}/health/authority",
                                    f"{I}/health/authority",
                                    f"http://127.0.0.1:{PORTS['authority']}/health")]
    check("readiness reports it: /health/authority 503 on Weespas, commerce and InSAR, and the "
          "authority process's /health 503 — each in bounded time",
          all(s == 503 and t < DOWNSTREAM_503_BOUND_S for s, t, _ in ready),
          str([(s, round(t, 2)) for s, t, _ in ready]))
    # The other kind of outage: the primary's host still completes TCP handshakes (or a
    # middlebox does) but nothing answers — a hung host, a partition. Here every attempt waits
    # for a connect timeout; without one (the request pool before 2026-11-05) for ever.
    silent = socket.socket()
    silent.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    silent.bind(("127.0.0.1", PORTS["pg_auth"]))
    silent.listen(512)                                  # never accept()ed
    note("a listener that accepts TCP and never answers now holds the authority's port")
    try:
        bounded_503s(outage_samples(live, dead, rounds=2), "against a silent primary")
        ready = [timed_get(u) for u in (f"http://127.0.0.1:{PORTS['weespas']}/health/authority",
                                        f"http://127.0.0.1:{PORTS['commerce']}/health/authority",
                                        f"{I}/health/authority")]
        check("…and readiness: /health/authority 503 on all three, in bounded time",
              all(s == 503 and t < DOWNSTREAM_503_BOUND_S for s, t, _ in ready),
              str([(s, round(t, 2)) for s, t, _ in ready]))
    finally:
        silent.close()
    stack.pg("pg_auth", PORTS["pg_auth"], "start")
    t0 = time.monotonic()
    ok = False
    for _ in range(40):
        if probe(live) == OK3:
            ok = True
            break
        time.sleep(0.25)
    back = time.monotonic() - t0
    check(f"database back: live device accepted again on all three ({back:.2f}s), revoked one still refused",
          ok and probe(dead) == DENIED3, f"{probe(live)} {probe(dead)}")
    ready = [timed_get(u)[0] for u in (f"http://127.0.0.1:{PORTS['weespas']}/health/authority",
                                       f"http://127.0.0.1:{PORTS['commerce']}/health/authority",
                                       f"{I}/health/authority")]
    check("readiness back: /health/authority 200 on all three", ready == [200, 200, 200], str(ready))
    ok, seen = never_accepted([dead])
    check("recovery never reactivates the revoked session (2 s of probing)", ok, str(seen))

    # A frozen authority (network partition / hung process): bounded time, 503.
    wp = stack.procs["weespas"]
    wp.send_signal(signal.SIGSTOP)
    t0 = time.monotonic()
    pc = httpx.get(f"{C}/me/saves", headers=bearer(live["c"]), timeout=10).status_code
    tc = time.monotonic() - t0
    t0 = time.monotonic()
    pi = httpx.get(f"{I}/aois", headers=bearer(live["i"]), timeout=10).status_code
    ti = time.monotonic() - t0
    wp.send_signal(signal.SIGCONT)
    check(f"Weespas frozen (SIGSTOP): commerce {pc} in {tc:.2f}s, InSAR {pi} in {ti:.2f}s — 503 within "
          "their read timeout, never a hang", pc == 503 and pi == 503 and tc < 5 and ti < 5)
    time.sleep(0.5)
    check("Weespas resumed: accepted again", probe(live) == OK3, str(probe(live)))

    # Lock pressure: the decision query blocked → statement timeout → 503, never 200.
    import psycopg2
    conn = psycopg2.connect(host="127.0.0.1", port=PORTS["pg_auth"], user="e2e", dbname="weespas")
    cur = conn.cursor()
    cur.execute("LOCK TABLE users IN ACCESS EXCLUSIVE MODE")
    note("users table locked ACCESS EXCLUSIVE in another transaction")
    t0 = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(24) as pool:
        res = list(pool.map(lambda i: httpx.get(f"{C}/me/saves" if i % 2 else f"{I}/aois",
                                                headers=bearer(live["c"] if i % 2 else live["i"]),
                                                timeout=15).status_code, range(24)))
    took = time.monotonic() - t0
    # Weespas' OWN routes decide on the request pool, behind the analytics write: both used to
    # wait for as long as the lock was held. A fresh client (no analytics cookie: the INSERT
    # path, whose FK to users is what the lock blocks) and the revoked device too.
    own = [timed_get(f"{W}/auth/me", d["w"]) for d in (live, dead)] + \
          [timed_get(f"{W}/insar/verify", d["i"]) for d in (live, dead)]
    conn.rollback()
    conn.close()
    check(f"24 concurrent downstream requests under the lock: all 503, none 200 ({took:.1f}s total)",
          set(res) == {503}, str(sorted(set(res))))
    check(f"Weespas' own /auth/me and /insar/verify under the lock: 503 in bounded time "
          f"(≤ {max(t for _, t, _ in own):.2f}s), live and revoked alike",
          all(s == 503 and t < WEESPAS_503_BOUND_S for s, t, _ in own), str([(s, round(t, 2)) for s, t, _ in own]))
    check("lock released: live accepted again, revoked still refused",
          probe(live) == OK3 and probe(dead) == DENIED3, f"{probe(live)} {probe(dead)}")


def scenario_concurrency(stack: Stack, erin: dict) -> None:
    print("\n[token issuance racing revocation, over real HTTP]")
    a = device(erin["token"])
    minted_total = 0
    for trial in range(5):
        b_tok = sign_in(erin, f"race-{trial}")

        def mint(path):
            try:
                r = httpx.get(f"{W}/{path}/session-token", headers=bearer(b_tok), timeout=30)
            except httpx.TimeoutException:
                return path, None
            return path, (r.json()["token"] if r.status_code == 200 else None)

        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            racers = [pool.submit(mint, p) for p in ["commerce", "insar"] * 6]
            rv = httpx.delete(f"{W}/me/sessions/{claims(b_tok)['sid']}", headers=bearer(a["w"]), timeout=60)
            tokens = [f.result() for f in racers]
        assert rv.status_code == 200, rv.text
        for path, tok in tokens:
            if tok is None:
                continue
            minted_total += 1
            url = f"{C}/me/saves" if path == "commerce" else f"{I}/aois"
            if httpx.get(url, headers=bearer(tok)).status_code != 401:
                check(f"trial {trial}: a token minted in the race was accepted", False, path)
    check(f"5 trials × 12 concurrent mints racing the sign-out: {minted_total} tokens handed out, "
          "every one refused after the sign-out", True)
    check("A unaffected", probe(a) == OK3)


def scenario_stream(stack: Stack, fay: dict) -> None:
    print("\n[an open SSE stream (/insar/contact/stream) ends at the revocation, delivers nothing after]")
    a = device(fay["token"])
    b = device(sign_in(fay, "stream-device"))
    frames: list[str] = []
    done = threading.Event()

    def read():
        with httpx.stream("GET", f"{W}/insar/contact/stream", headers=bearer(b["i"]), timeout=30) as r:
            frames.append(f"status {r.status_code}")
            for line in r.iter_lines():
                frames.append(line)
        done.set()

    t = threading.Thread(target=read, daemon=True)
    t.start()
    time.sleep(1.0)
    bus = stack.redis(db=0)
    channel = f"contact-events:{b['sub']}"
    bus.publish(channel, json.dumps({"kind": "contact", "n": 1}))
    time.sleep(0.5)
    rv = httpx.delete(f"{W}/me/sessions/{b['sid']}", headers=bearer(a["w"]))
    bus.publish(channel, json.dumps({"kind": "contact", "n": 2}))
    done.wait(10)
    data = [f for f in frames if f.startswith("data:")]
    check("the stream was open and delivered the event published before the sign-out",
          frames[:1] == ["status 200"] and any('"n": 1' in f for f in data), str(frames[:6]))
    check("the event published after the sign-out was NOT delivered, and the stream ended",
          rv.status_code == 200 and not any('"n": 2' in f for f in data) and done.is_set(), str(frames[-4:]))


def scenario_workers(stack: Stack, gil: dict) -> None:
    print("\n[worker independence: two Weespas instances and the dedicated authority process — "
          "no revocation worker, no shared memory, only the database]")
    wb = f"http://127.0.0.1:{PORTS['weespas_b']}/api/v1"
    au = f"http://127.0.0.1:{PORTS['authority']}/internal/auth/introspect"

    def active(tok: str):
        r = httpx.post(au, json={"token": tok}, headers={"X-Service-Secret": COMMERCE_SECRET}, timeout=10)
        return r.json().get("active") if r.status_code == 200 else r.status_code

    def me_b(d):
        return httpx.get(f"{wb}/auth/me", headers=bearer(d["w"])).status_code

    check("no Celery / revocation worker is part of this stack (none was started)",
          not any("celery" in n or "worker" in n for n in stack.procs), str(sorted(stack.procs)))
    a = device(gil["token"])
    b = device(sign_in(gil, "worker-b"))
    check("before: B accepted by instance A, instance B and the authority process",
          probe(b) == OK3 and me_b(b) == 200 and active(b["c"]) is True)
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        warm = list(pool.map(lambda _: active(b["c"]), range(16)))   # the authority's pool is warm
    rv = httpx.delete(f"{W}/me/sessions/{b['sid']}", headers=bearer(a["w"]))   # through instance A
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        after = list(pool.map(lambda _: active(b["c"]), range(32)))
    check("B signed out through instance A: instance B refuses it on its very next request",
          rv.status_code == 200 and me_b(b) == 401, f"{rv.status_code} {me_b(b)}")
    check(f"…and the authority process: {len(after)} concurrent introspections right after, all inactive "
          f"(warm before: {len(warm)} active)", set(warm) == {True} and set(after) == {False}, f"{set(warm)} {set(after)}")
    check("A still accepted by both instances and the authority process",
          probe(a) == OK3 and me_b(a) == 200 and active(a["c"]) is True)
    c = device(sign_in(gil, "worker-c"))
    rv = httpx.delete(f"{wb}/me/sessions/{c['sid']}", headers=bearer(a["w"]))   # through instance B
    check("C signed out through instance B: refused by instance A, commerce, InSAR and the authority process",
          rv.status_code == 200 and probe(c) == DENIED3 and active(c["c"]) is False, f"{rv.status_code} {probe(c)}")


def run_status(stack: Stack, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([REPO / "weespas/.venv/bin/python", "-m", "PE.weespas.scripts.revocation_status",
                           *args], env={**os.environ, **stack.wenv}, cwd=stack.dir / "wcwd",
                          capture_output=True, text=True)


def scenario_rollout_fence(stack: Stack, dead: dict, live: dict) -> None:
    print("\n[rollout: an un-upgraded (pre-M3, 5653671) commerce instance next to the M3 stack]")

    def m2(dev):
        return httpx.get(f"{C_M2}/me/saves", headers=bearer(dev["c"])).status_code

    h3 = httpx.get(f"http://127.0.0.1:{PORTS['commerce']}/health").json()
    h2 = httpx.get(f"http://127.0.0.1:{PORTS['commerce_m2']}/health").json()
    check("operators can find un-upgraded instances: M3 commerce /health says "
          "authorization=session_authority, the M2 one does not",
          h3.get("authorization") == "session_authority" and h2.get("authorization") != "session_authority",
          f"M3 {h3} M2 {h2}")
    stack.redis().delete("pe:auth_store:checkpoint")
    check("fenced (no checkpoint — Weespas M3 retires it at start, nothing re-creates it): "
          "M2 commerce refuses EVERY token with 503, the revoked one included",
          m2(dead) == 503 and m2(live) == 503, f"{m2(dead)} {m2(live)}")
    st = run_status(stack)
    check("revocation_status: exit 0, legacy checkpoint absent", st.returncode == 0
          and '"legacy_store_checkpoint": "absent"' in st.stdout, st.stdout[-300:] + st.stderr[-300:])

    # A Redis snapshot from before the revocation is restored (or anything else re-creates the
    # pre-M3 checkpoint) while the M2 instance is still in traffic.
    plant_pre_m3_state(stack, [dead, live])
    st = run_status(stack)
    check("revocation_status detects it: exit 1, legacy checkpoint PRESENT",
          st.returncode == 1 and '"legacy_store_checkpoint": "PRESENT"' in st.stdout, st.stdout[-300:])
    residual = m2(dead)
    check("UNSAFE: the M2 instance now ACCEPTS the REVOKED session (200) — while M3 commerce / InSAR "
          "refuse it. A pre-M3 instance cannot safely remain in production traffic",
          residual == 200 and probe(dead) == DENIED3, f"M2 {residual}, M3 {probe(dead)}")
    out = run_status(stack, "--fence-legacy-store")
    check("operator fence (revocation_status --fence-legacy-store): checkpoint removed, exit 0",
          out.returncode == 0 and '"legacy_store_checkpoint": "removed"' in out.stdout
          and '"now": "absent"' in out.stdout, out.stdout[-200:] + out.stderr[-300:])
    check("M2 commerce back to refusing everything (503)", m2(dead) == 503 and m2(live) == 503)

    # The fence is a one-off deletion, not a standing control: the next restore re-opens it.
    plant_pre_m3_state(stack, [dead, live])
    again = m2(dead)
    check("the fence does not stay: another restore and the M2 instance accepts the revoked session "
          "again (200) — fencing alone is not enough, the instance must be drained",
          again == 200, str(again))
    stack.restart("weespas", f"http://127.0.0.1:{PORTS['weespas']}/health")
    check("a Weespas M3 (re)start fences too (LEGACY_STORE_FENCE_ON_STARTUP): checkpoint gone, M2 503 again",
          stack.redis().get("pe:auth_store:checkpoint") is None and m2(dead) == 503 and m2(live) == 503)
    m2p = stack.procs.pop("commerce_m2")
    m2p.terminate()
    m2p.wait(timeout=20)
    note("M2 commerce drained (stopped) — the only state in which the residual cannot recur")
    plant_pre_m3_state(stack, [dead, live])
    check("M3 commerce / InSAR were never affected: revoked 401, live 200 — even with the checkpoint back",
          probe(dead) == DENIED3 and probe(live) == OK3, f"{probe(dead)} {probe(live)}")
    run_status(stack, "--fence-legacy-store")


def parse_args(argv: list[str]) -> bool:
    """--with-m2, or nothing. Anything else is refused rather than ignored."""
    if any(a in ("-h", "--help") for a in argv):
        print(__doc__)
        raise SystemExit(0)
    unknown = [a for a in argv if a != "--with-m2"]
    if unknown:
        sys.stderr.write(f"unknown argument(s): {' '.join(unknown)}\n"
                         f"usage: {Path(sys.argv[0]).name} [--with-m2]   (-h for help)\n")
        raise SystemExit(2)
    return "--with-m2" in argv


def main(argv: list[str] | None = None) -> int:
    global WITH_M2
    WITH_M2 = parse_args(sys.argv[1:] if argv is None else argv)
    print(f"stack: ports {PORTS}  --with-m2: {WITH_M2}", flush=True)
    t0 = time.monotonic()
    stack = Stack()
    try:
        stack.start()
        carol, bob = signup(stack, "carol"), signup(stack, "bob")
        devs = scenario_device_revocation_and_stale_snapshot(stack, carol, bob)
        scenario_redis_down_and_restarts(stack, devs, carol)
        scenario_account_wide(stack, signup(stack, "dave"), bob)
        scenario_authority_down(stack, devs["a"], devs["b"])
        scenario_concurrency(stack, signup(stack, "erin"))
        scenario_stream(stack, signup(stack, "fay"))
        scenario_workers(stack, signup(stack, "gil"))
        if WITH_M2:
            scenario_rollout_fence(stack, devs["b"], devs["a"])
    except BaseException as exc:
        # A scenario that raises has not passed: say which, and still print the tally.
        check(f"scenario aborted: {type(exc).__name__}: {str(exc)[:200]}", False)
        if not isinstance(exc, Exception):
            raise
    finally:
        stack.stop()
    failed = [n for n, ok in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed in {time.monotonic() - t0:.0f}s"
          f"{'' if WITH_M2 else '  (M2 rollout scenario NOT run: --with-m2)'}")
    for n in failed:
        print(f"  FAILED: {n}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
