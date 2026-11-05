#!/usr/bin/env python3
"""Authenticated-request benchmark: Weespas, commerce and InSAR on a throwaway local stack.

Measures what one authorization decision costs on each service's protected path, under the
same workload, so the Redis-marker design (baseline) and the authoritative design can be
compared on equal terms. Starts its own processes on private ports — never a developer's
database or Redis:

  * redis-server                  (shared cache / OTP store; pre-M3: also the auth store)
  * PostgreSQL cluster "auth"     Weespas' database — the session authority
  * PostgreSQL cluster "app"      commerce's database (separate, so an authority outage is
                                  not also a commerce-database outage)
  * weespas / commerce / InSAR    one uvicorn process each (no --workers), as in dev/

Workload: ACCOUNTS accounts × DEVICES signed-in devices; every device holds a Weespas access
token and a commerce + InSAR token minted from it. Load is closed-loop: CONCURRENCY clients,
each picking a random device per request, for DURATION seconds after a warm-up.

  Weespas   GET /api/v1/auth/me      commerce   GET /api/v1/me/saves      InSAR   GET /aois

Post-M3, `--authority main` points commerce / InSAR at the Weespas API process itself and
`--authority dedicated --authority-workers N` at PE.weespas.authority_app (the same decision code,
without the browser middleware stack) on its own port. The baseline ignores both.

Phases: steady state at concurrency 16 and 64; then the shared Redis killed; then the Weespas
PostgreSQL stopped (authority outage). For each: p50 / p95 / p99 latency, throughput, status
mix; for the steady state also Weespas-database transactions + rows fetched per request, peak
connections to the Weespas database, and Redis commands per request. Outage phases count every
request (no warm-up) with a 10 s client timeout, so a hang shows up as ReadTimeout.

The same file runs against the baseline: extract it (`git archive 5653671`), link this repo's
.venv directories into it, copy this script in, and run it from there.

    weespas/.venv/bin/python dev/bench/auth_bench.py --out results.json [--label baseline]

Needs each service's .venv, redis-server, PostgreSQL ≥ 14 (initdb), dev/keys and
InSAR-Final-main/backend/data/demo.duckdb — the same prerequisites as dev/e2e.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import secrets
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[2]
KEYS = REPO / "dev" / "keys"
PORTS = {"redis": 16695, "pg_auth": 16955, "pg_app": 16956,
         "weespas": 18960, "commerce": 18963, "insar": 18962, "authority": 18964}
PASSWORD = "correct-horse-battery-1"
W = f"http://127.0.0.1:{PORTS['weespas']}"
C = f"http://127.0.0.1:{PORTS['commerce']}"
I = f"http://127.0.0.1:{PORTS['insar']}"
COMMERCE_SECRET = secrets.token_urlsafe(32)
INSAR_SECRET = secrets.token_urlsafe(32)


def _pgbin() -> Path:
    return Path(sorted(Path("/usr/lib/postgresql").glob("*/bin"))[-1])


class Stack:
    # Where commerce / InSAR ask the session authority (post-M3 only): "main" = the Weespas API
    # process itself, "dedicated" = PE.weespas.authority_app on its own port with N workers.
    authority = "main"
    authority_workers = 1

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="pe-bench-"))
        self.procs: dict[str, subprocess.Popen] = {}
        self.pgbin = _pgbin()

    def spawn(self, name: str, argv, env: dict, cwd: Path) -> Path:
        log = self.dir / f"{name}.log"
        self.procs[name] = subprocess.Popen([str(a) for a in argv], env={**os.environ, **env},
                                            cwd=cwd, stdout=log.open("w"), stderr=subprocess.STDOUT)
        return log

    def pg_start(self, name: str, port: int, *, init: bool) -> None:
        data = self.dir / name
        if init:
            subprocess.run([self.pgbin / "initdb", "-D", data, "-U", "bench", "--auth=trust",
                            "-E", "UTF8", "--locale=C"], check=True, capture_output=True)
            (self.dir / f"{name}-sock").mkdir()
        subprocess.run([self.pgbin / "pg_ctl", "-D", data, "-w", "-l", self.dir / f"{name}.log", "-o",
                        f"-p {port} -c listen_addresses=127.0.0.1 -k {self.dir / (name + '-sock')} "
                        f"-c fsync=off -c max_connections=200", "start"], check=True, capture_output=True)

    def pg_stop(self, name: str) -> None:
        subprocess.run([self.pgbin / "pg_ctl", "-D", self.dir / name, "-m", "immediate", "stop"],
                       capture_output=True)

    def start(self) -> None:
        d = self.dir
        root = d / "root"
        root.mkdir()
        (root / "PE").symlink_to(REPO)
        self.redis_argv = ["redis-server", "--port", PORTS["redis"], "--bind", "127.0.0.1",
                           "--save", "", "--appendonly", "no", "--dir", d]
        self.spawn("redis", self.redis_argv, {}, d)
        self.pg_start("pg_auth", PORTS["pg_auth"], init=True)
        self.pg_start("pg_app", PORTS["pg_app"], init=True)
        subprocess.run([self.pgbin / "createdb", "-h", "127.0.0.1", "-p", str(PORTS["pg_auth"]),
                        "-U", "bench", "weespas"], check=True)
        subprocess.run([self.pgbin / "createdb", "-h", "127.0.0.1", "-p", str(PORTS["pg_app"]),
                        "-U", "bench", "commerce"], check=True)
        redis_url = f"redis://127.0.0.1:{PORTS['redis']}"
        self.outbox = d / "sms-outbox.jsonl"
        # A superset of both designs' settings: each version ignores the ones it does not know.
        wenv = {
            "PYTHONPATH": str(root), "APP_ENV": "test", "SMS_PROVIDER": "test_outbox",
            "SMS_TEST_OUTBOX_PATH": str(self.outbox), "COOKIE_SECURE": "false",
            "DATABASE_URL": f"postgresql+psycopg2://bench@127.0.0.1:{PORTS['pg_auth']}/weespas",
            "SECRET_KEY": secrets.token_urlsafe(48),
            "REDIS_URL": f"{redis_url}/0", "AUTH_EPOCH_REDIS_URL": f"{redis_url}/5",
            "CELERY_BROKER_URL": f"{redis_url}/1", "CELERY_RESULT_BACKEND": f"{redis_url}/1",
            "INSAR_JWT_PRIVATE_KEY_PATH": str(KEYS / "insar_jwt_private.pem"),
            "INSAR_JWT_PUBLIC_KEY_PATH": str(KEYS / "insar_jwt_public.pem"),
            "OTP_SEND_COOLDOWN_S": "1", "REVOCATION_WORKER_ENABLED": "true",
            "COMMERCE_INTROSPECTION_SECRET": COMMERCE_SECRET,
            "INSAR_INTROSPECTION_SECRET": INSAR_SECRET,
        }
        (d / "wcwd").mkdir()
        subprocess.run([REPO / "weespas/.venv/bin/python", "-c",
                        "import PE.weespas.main; from PE.weespas.core.database import create_tables; create_tables()"],
                       env={**os.environ, **wenv}, cwd=d / "wcwd", check=True, capture_output=True)
        self.spawn("weespas", [REPO / "weespas/.venv/bin/python", "-m", "uvicorn", "PE.weespas.main:app",
                               "--host", "127.0.0.1", "--port", PORTS["weespas"], "--no-access-log"],
                   wenv, d / "wcwd")
        authority_url = W
        if self.authority == "dedicated":
            authority_url = f"http://127.0.0.1:{PORTS['authority']}"
            self.spawn("authority", [REPO / "weespas/.venv/bin/python", "-m", "uvicorn",
                                     "PE.weespas.authority_app:app", "--host", "127.0.0.1",
                                     "--port", PORTS["authority"], "--no-access-log",
                                     "--workers", self.authority_workers], wenv, d / "wcwd")
            wait_http(f"{authority_url}/health", self)
        (d / "ccwd").mkdir()
        self.spawn("commerce", [REPO / "commerce/.venv/bin/python", "-m", "uvicorn", "PE.commerce.main:app",
                                "--host", "127.0.0.1", "--port", PORTS["commerce"], "--no-access-log"], {
            "PYTHONPATH": str(root), "COMMERCE_ENV": "development",
            "DATABASE_URL": f"postgresql+psycopg2://bench@127.0.0.1:{PORTS['pg_app']}/commerce",
            "COMMERCE_JWT_PUBLIC_KEY_PATH": str(KEYS / "insar_jwt_public.pem"),
            "REDIS_URL": f"{redis_url}/3", "COMMERCE_AUTH_EPOCH_REDIS_URL": f"{redis_url}/5",
            "WEESPAS_URL": W, "WEESPAS_AUTHORITY_URL": authority_url,
            "WEESPAS_INTROSPECTION_SECRET": COMMERCE_SECRET,
        }, d / "ccwd")
        backend = REPO / "InSAR-Final-main/backend"
        self.spawn("insar", [backend / ".venv/bin/python", "-m", "uvicorn", "app.main:app",
                             "--host", "127.0.0.1", "--port", PORTS["insar"], "--no-access-log"], {
            "INSAR_ENV": "development", "INSAR_JWT_PUBLIC_KEY_PATH": str(KEYS / "insar_jwt_public.pem"),
            "INSAR_AUTH_EPOCH_REDIS_URL": f"{redis_url}/5", "REDIS_URL": "",
            "INSAR_WEESPAS_URL": authority_url, "INSAR_WEESPAS_INTROSPECTION_SECRET": INSAR_SECRET,
        }, backend)
        for url in (f"{W}/health", f"{C}/health", f"{I}/health"):
            wait_http(url, self)
        # Pre-M3 Weespas publishes to the shared store; commerce / InSAR refuse until its worker
        # has verified it. Post-M3 there is no such dependency (the route answers 200 at once).
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                if httpx.get(f"{W}/health/revocation", timeout=5).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.25)

    def kill(self, name: str) -> None:
        p = self.procs.pop(name)
        p.kill()
        p.wait(timeout=10)

    def stop(self) -> None:
        for p in self.procs.values():
            p.send_signal(signal.SIGTERM)
        for p in self.procs.values():
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        for name in ("pg_auth", "pg_app"):
            self.pg_stop(name)
        shutil.rmtree(self.dir, ignore_errors=True)


def wait_http(url: str, stack: Stack, tries: int = 240) -> None:
    for _ in range(tries):
        try:
            if httpx.get(url, timeout=2).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    for name in stack.procs:
        sys.stderr.write(f"--- {name}\n{(stack.dir / (name + '.log')).read_text()[-2000:]}\n")
    raise SystemExit(f"{url} did not come up")


# ---- accounts ------------------------------------------------------------------------------

def code_for(stack: Stack, phone: str) -> str:
    for _ in range(100):
        if stack.outbox.exists():
            hits = [json.loads(l) for l in stack.outbox.read_text().splitlines() if l.strip()]
            hits = [h for h in hits if h.get("to") == phone]
            if hits:
                return hits[-1]["code"]
        time.sleep(0.1)
    raise AssertionError(f"no code for {phone}")


def make_devices(stack: Stack, accounts: int, devices: int) -> list[dict]:
    out = []
    for n in range(accounts):
        phone = "+2547" + "".join(secrets.choice("0123456789") for _ in range(8))
        email = f"bench{n}-{secrets.token_hex(3)}@bench.example"
        r = httpx.post(f"{W}/api/v1/auth/register", json={"name": f"Bench {n}", "email": email,
                                                         "phone": phone, "password": PASSWORD})
        assert r.status_code == 202, r.text
        v = httpx.post(f"{W}/api/v1/auth/register/verify", json={
            "registration_id": r.json()["registration_id"], "otp": code_for(stack, phone)})
        assert v.status_code == 201, v.text
        tokens = [v.json()["token"]]
        for k in range(devices - 1):
            lg = httpx.post(f"{W}/api/v1/auth/login", json={"email": email, "password": PASSWORD},
                            headers={"User-Agent": f"bench-device-{k}"})
            assert lg.status_code == 200, lg.text
            tokens.append(lg.json()["token"])
        for t in tokens:
            h = {"Authorization": f"Bearer {t}"}
            c = httpx.get(f"{W}/api/v1/commerce/session-token", headers=h)
            i = httpx.get(f"{W}/api/v1/insar/session-token", headers=h)
            assert c.status_code == 200 and i.status_code == 200, (c.text, i.text)
            # Like a browser: each device keeps the analytics visitor cookie Weespas set on its
            # first response (without it every request inserts a new user_sessions row).
            out.append({"weespas": t, "commerce": c.json()["token"], "insar": i.json()["token"],
                        "cookie": c.cookies.get("weespas_session") or secrets.token_hex(16)})
    return out


# ---- resource counters -----------------------------------------------------------------------

def pg_counters() -> dict:
    import psycopg2
    conn = psycopg2.connect(host="127.0.0.1", port=PORTS["pg_auth"], user="bench", dbname="postgres")
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT xact_commit + xact_rollback, tup_fetched, tup_returned "
                    "FROM pg_stat_database WHERE datname = 'weespas'")
        x, fetched, returned = cur.fetchone()
    conn.close()
    return {"xacts": int(x), "tup_fetched": int(fetched), "tup_returned": int(returned)}


class ConnSampler(threading.Thread):
    """Peak / mean client connections to the Weespas database while a phase runs."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.samples: list[int] = []
        self.stop_evt = threading.Event()

    def run(self) -> None:
        import psycopg2
        try:
            conn = psycopg2.connect(host="127.0.0.1", port=PORTS["pg_auth"], user="bench", dbname="postgres")
            conn.autocommit = True
        except Exception:
            return
        while not self.stop_evt.is_set():
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = 'weespas' "
                                "AND backend_type = 'client backend'")
                    self.samples.append(int(cur.fetchone()[0]))
            except Exception:
                break
            time.sleep(0.05)
        conn.close()


def redis_commands() -> int | None:
    import redis
    try:
        return int(redis.Redis(port=PORTS["redis"]).info("stats")["total_commands_processed"])
    except Exception:
        return None


# ---- load ------------------------------------------------------------------------------------

TARGETS = {
    "weespas": (f"{W}/api/v1/auth/me", "weespas"),
    "commerce": (f"{C}/api/v1/me/saves", "commerce"),
    "insar": (f"{I}/aois", "insar"),
}


async def _load(url: str, creds: list[tuple[str, dict]], concurrency: int, duration: float,
                warmup: float, timeout: float, introspect: bool = False) -> dict:
    lat: list[float] = []
    statuses: dict[str, int] = {}
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
        start = time.perf_counter()
        measure_from = start + warmup
        stop_at = measure_from + duration

        async def worker() -> None:
            while True:
                t0 = time.perf_counter()
                if t0 >= stop_at:
                    return
                try:
                    token, cookies = random.choice(creds)
                    if introspect:   # the session authority itself, as commerce calls it
                        r = await client.post(url, json={"token": token},
                                              headers={"X-Service-Secret": COMMERCE_SECRET})
                    else:
                        r = await client.get(url, headers={"Authorization": f"Bearer {token}"},
                                             cookies=cookies)
                    code = str(r.status_code)
                except httpx.HTTPError as exc:
                    code = type(exc).__name__
                t1 = time.perf_counter()
                if t0 >= measure_from:
                    lat.append(t1 - t0)
                    statuses[code] = statuses.get(code, 0) + 1

        await asyncio.gather(*(worker() for _ in range(concurrency)))
    lat.sort()

    def pct(p: float) -> float | None:
        if not lat:
            return None
        return round(lat[min(len(lat) - 1, int(len(lat) * p))] * 1000, 2)
    return {"requests": len(lat), "rps": round(len(lat) / duration, 1),
            "p50_ms": pct(0.50), "p95_ms": pct(0.95), "p99_ms": pct(0.99),
            "mean_ms": round(statistics.fmean(lat) * 1000, 2) if lat else None,
            "status": statuses}


def run_phase(target: str, devices: list[dict], concurrency: int, duration: float,
              warmup: float = 2.0, resources: bool = True, timeout: float = 30.0) -> dict:
    if target == "authority":
        base = f"http://127.0.0.1:{PORTS['authority']}" if Stack.authority == "dedicated" else W
        url, kind = f"{base}/internal/auth/introspect", "commerce"
    else:
        url, kind = TARGETS[target]
    creds = [(d[kind], {"weespas_session": d["cookie"]} if kind == "weespas" else {})
             for d in devices]
    before_pg = pg_counters() if resources else None
    before_redis = redis_commands() if resources else None
    sampler = ConnSampler() if resources else None
    if sampler:
        sampler.start()
    res = asyncio.run(_load(url, creds, concurrency, duration, warmup, timeout,
                            introspect=target == "authority"))
    if sampler:
        sampler.stop_evt.set()
        sampler.join(timeout=5)
    if resources:
        after_pg = pg_counters()
        after_redis = redis_commands()
        # Counters cover warm-up too: divide by every request sent, not only the measured ones.
        sent = max(1.0, res["requests"] * (duration + warmup) / duration)
        res["weespas_db"] = {
            "xacts_per_req": round((after_pg["xacts"] - before_pg["xacts"]) / sent, 2),
            "tup_fetched_per_req": round((after_pg["tup_fetched"] - before_pg["tup_fetched"]) / sent, 2),
            "conn_peak": max(sampler.samples) if sampler.samples else None,
            "conn_mean": round(statistics.fmean(sampler.samples), 1) if sampler.samples else None,
        }
        if before_redis is not None and after_redis is not None:
            res["redis_cmds_per_req"] = round((after_redis - before_redis) / sent, 2)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", default="")
    ap.add_argument("--accounts", type=int, default=10)
    ap.add_argument("--devices", type=int, default=3)
    ap.add_argument("--duration", type=float, default=15.0)
    ap.add_argument("--outage-duration", type=float, default=5.0)
    ap.add_argument("--authority", choices=["main", "dedicated"], default="main")
    ap.add_argument("--authority-workers", type=int, default=1)
    ap.add_argument("--only-authority", action="store_true",
                    help="post-M3: load POST /internal/auth/introspect directly (c16, c64) and stop")
    args = ap.parse_args()
    Stack.authority, Stack.authority_workers = args.authority, args.authority_workers
    stack = Stack()
    results: dict = {"label": args.label, "accounts": args.accounts, "devices": args.devices,
                     "authority": f"{args.authority} x{args.authority_workers}",
                     "duration_s": args.duration, "git": subprocess.run(
                         ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                         capture_output=True, text=True).stdout.strip(), "phases": {}}
    try:
        stack.start()
        devices = make_devices(stack, args.accounts, args.devices)
        results["sessions"] = len(devices)
        if args.only_authority:
            for conc in (16, 64):
                key = f"authority/c{conc}/introspect"
                print(f"[{key}]", flush=True)
                results["phases"][key] = run_phase("authority", devices, conc, args.duration)
                print("   ", json.dumps(results["phases"][key]), flush=True)
            return _finish(None, results, args)     # (the finally below stops the stack)
        for conc in (16, 64):
            for target in TARGETS:
                key = f"steady/c{conc}/{target}"
                print(f"[{key}]", flush=True)
                results["phases"][key] = run_phase(target, devices, conc, args.duration)
                print("   ", json.dumps(results["phases"][key]), flush=True)
        # Shared Redis down.
        stack.kill("redis")
        for target in TARGETS:
            key = f"redis_down/c16/{target}"
            print(f"[{key}]", flush=True)
            results["phases"][key] = run_phase(target, devices, 16, args.outage_duration,
                                               warmup=0.0, resources=False, timeout=10.0)
            print("   ", json.dumps(results["phases"][key]), flush=True)
        stack.spawn("redis-restarted", stack.redis_argv, {}, stack.dir)
        time.sleep(1.0)
        # Session authority (the Weespas database) down.
        stack.pg_stop("pg_auth")
        for target in TARGETS:
            key = f"authority_db_down/c16/{target}"
            print(f"[{key}]", flush=True)
            results["phases"][key] = run_phase(target, devices, 16, args.outage_duration,
                                               warmup=0.0, resources=False, timeout=10.0)
            print("   ", json.dumps(results["phases"][key]), flush=True)
    finally:
        stack.stop()
    return _finish(None, results, args)


def _finish(stack, results: dict, args) -> int:
    if stack is not None:
        stack.stop()
    Path(args.out).write_text(json.dumps(results, indent=2))
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
