#!/usr/bin/env python3
"""Product-journey and capacity benchmark for Weespas, commerce and InSAR (any commit).

Successor to auth_bench.py (kept for the M3 record): that one measured three probe endpoints;
this one measures the product journeys, attributes server-side time, and drives the capacity
scenarios of dev/bench/RESULTS.md. Methodology, fixtures and caveats are documented there.

Starts a THROWAWAY stack for the tree under test (`--tree`, default this repository; historical
commits are `git archive` extracts with this repo's venvs linked in) on private ports:

  redis-server · PostgreSQL "auth" (Weespas, the session authority) · PostgreSQL+PostGIS "app"
  (commerce) · weespas · commerce · InSAR · optionally the dedicated authority process

Both PostgreSQL clusters run with fsync ON (production durability: commits cost a WAL flush).
Every service runs behind dev/bench/pe_bench_timing.py, which reports server-side time per
request (app, db + statement count, pool wait, authority call, Redis) in a Server-Timing header.

Plans (`--plan`, comma-separated; each prints and records its results):
  journeys   closed loop, one journey at a time, at each `--conc` level
  ramp       open loop (Poisson arrivals), the mixed workload at increasing rates until the
             service is past its sustainable limit (`--ramp`)
  scenario   open loop at fixed rates for fixed durations (`--scenario rate:seconds,...`), with
             revocation probes running throughout (`--probes`)
  outage     a scenario with failures injected while load runs (see run_outage)

Integrity: holds a host-wide lock (/tmp/pe-bench-host.lock) for the whole run and measures the
CPU used on the host by processes that are NOT part of this run ("foreign" CPU) in every phase,
so a phase disturbed by anything else on the machine is flagged in its result.

    weespas/.venv/bin/python dev/bench/product_bench.py --out r.json --plan journeys
"""
from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import math
import multiprocessing as mp
import os
import random
import secrets
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

HARNESS = Path(__file__).resolve().parent
REPO = HARNESS.parents[1]
OVERLAY = os.environ.get("BENCH_FAST_HTTP_OVERLAY", "")   # dir with uvloop + httptools (--fast-http)
PASSWORD = "correct-horse-battery-1"
HZ = os.sysconf("SC_CLK_TCK")
# Host-wide benchmark locks, taken in this order. The first is the one another benchmark campaign
# on this host was observed to hold (flock); honouring it serialises the two campaigns.
LOCK_PATHS = ["/tmp/pe-host-bench.lock", "/tmp/pe-bench-host.lock"]
QUIET_CPU = 1.3               # foreign cores the host must be below before a phase starts
# Foreign CPU = host CPU used by processes that are not part of this run. On the dev host the
# floor is ~0.9–1.0 core with nothing else running (two editor/agent sessions, VS Code server,
# kernel softirq — measured, RESULTS.md), the same for every run compared. What invalidates a
# comparison is another benchmark or test suite: > ~1 core above that floor.
FOREIGN_CPU_LIMIT = 1.5       # cores of foreign CPU in a phase above which it is re-run / flagged
TOWNS = [("nairobi", -1.2864, 36.8172), ("mombasa", -4.0435, 39.6682), ("kisumu", -0.0917, 34.7680),
         ("nakuru", -0.3031, 36.0800), ("eldoret", 0.5143, 35.2698), ("garissa", -0.4532, 39.6461)]
# Feed queries follow where people are, not where shops are (fixture weights differ on purpose).
TOWN_QUERY_WEIGHTS = [0.45, 0.15, 0.12, 0.12, 0.10, 0.06]
WORDS = ["maize", "tomatoes", "phone", "kitenge", "shoes", "cement", "milk", "solar", "jiko", "soap"]
INSAR_AOIS = {   # aoi → (small bbox, first building id, building count) from demo.duckdb
    "huruma": ((36.870, -1.250, 36.876, -1.244), 100000, 1500),
    "mombasa": ((39.664, -4.064, 39.670, -4.058), 200000, 1100),
    "kilimani": ((36.784, -1.293, 36.790, -1.287), 100000, 1200),
}


# ---- journeys --------------------------------------------------------------------------------

# name → (service, why it represents a product journey). Request construction: build_request().
JOURNEYS = {
    # Weespas — shared authentication and security
    "w_login":          ("weespas", "password sign-in: bcrypt verify + a new device session"),
    "w_me":             ("weespas", "authenticated user request (every app start / page)"),
    "w_sessions":       ("weespas", "device list (account security page)"),
    "w_favorites":      ("weespas", "an ordinary authenticated read (saved properties)"),
    "w_mint_commerce":  ("weespas", "commerce session-token issuance (entering Trade)"),
    "w_mint_insar":     ("weespas", "InSAR session-token issuance (opening the risk map)"),
    "w_insar_verify":   ("weespas", "the InSAR SPA's token gate"),
    "w_revoke_device":  ("weespas", "sign one device out (DELETE /me/sessions/{sid})"),
    "w_revoke_all":     ("weespas", "sign out every other device (DELETE /me/sessions)"),
    # Commerce — everyday engagement and merchant operations
    "c_feed":           ("commerce", "proximity discovery: the home feed near the buyer"),
    "c_search":         ("commerce", "search near the buyer"),
    "c_shop_profile":   ("commerce", "merchant profile card"),
    "c_storefront":     ("commerce", "a seller's storefront with listings"),
    "c_saves":          ("commerce", "the buyer's saved listings"),
    "c_save_toggle":    ("commerce", "save / unsave a listing (a write)"),
    "c_shops_mine":     ("commerce", "seller console: my shop and catalogue"),
    "c_orders":         ("commerce", "orders list (settlement path: Redis denylist + DB)"),
    # InSAR — customer acquisition
    "i_aois":           ("insar", "AOI list (map start)"),
    "i_bundle":         ("insar", "AOI bundle, first visit (~0.8–1.1 MB)"),
    "i_bundle_304":     ("insar", "AOI bundle, returning visitor (If-None-Match → 304)"),
    "i_buildings":      ("insar", "area discovery: buildings in the map viewport"),
    "i_buildings_date": ("insar", "area discovery at a past date (time slider)"),
    "i_timeseries":     ("insar", "property detail: one building's movement history"),
    "i_risk":           ("insar", "area risk summary"),
    # The session authority itself (post-M3): the decision commerce / InSAR wait for
    "a_introspect":     ("authority", "one authorization decision, as commerce asks it"),
}
HISTORICAL = ["w_me", "c_feed", "c_saves", "c_shop_profile", "i_aois", "i_buildings",
              "i_timeseries", "a_introspect"]

# Request classes for the SLO (RESULTS.md, "Performance standards"). ORDINARY is held to the premium
# targets — the commerce feed and search included. The others are separately identified expensive
# operations, each with its own explicit budget (server-side p95, ms), reported, never dropped.
EXPENSIVE = {"w_login": ("password sign-in (bcrypt-12, the security parameter)", 1000),
             "i_buildings": ("InSAR geospatial query", 500), "i_buildings_date": ("InSAR geospatial query", 500),
             "i_risk": ("InSAR geospatial aggregate", 500), "i_bundle": ("InSAR AOI bundle, ~1 MB", 300)}


def journey_class(name: str) -> str:
    return EXPENSIVE[name][0] if name in EXPENSIVE else "ordinary"


# Mixed workload for ramp / scenario: requests per journey per active-user session hour,
# derived in RESULTS.md ("Nationwide workload model"). Weights are relative.
MIX = {
    "w_me": 6, "w_sessions": 0.3, "w_favorites": 1, "w_mint_commerce": 1, "w_mint_insar": 0.5,
    "w_insar_verify": 0.5, "w_login": 1,
    "c_feed": 12, "c_search": 3, "c_shop_profile": 5, "c_storefront": 2, "c_saves": 3,
    "c_save_toggle": 1.5, "c_shops_mine": 0.6, "c_orders": 0.6,
    "i_aois": 1, "i_bundle": 0.6, "i_bundle_304": 0.6, "i_buildings": 6, "i_buildings_date": 1,
    "i_timeseries": 3, "i_risk": 1,
}


def build_request(name: str, ctx: dict, rng: random.Random) -> tuple:
    """(method, url, headers, json_body, cookies) for one request of journey `name`."""
    W, C, I, A = ctx["urls"]["weespas"], ctx["urls"]["commerce"], ctx["urls"]["insar"], ctx["urls"]["authority"]
    d = rng.choice(ctx["devices"])
    wh = {"Authorization": f"Bearer {d['w']}"}
    ch = {"Authorization": f"Bearer {d['c']}"}
    ih = {"Authorization": f"Bearer {d['i']}"}
    ck = {"weespas_session": d["cookie"]}

    def near():
        town = rng.choices(TOWNS, TOWN_QUERY_WEIGHTS)[0]
        return town[1] + rng.uniform(-0.02, 0.02), town[2] + rng.uniform(-0.02, 0.02)

    if name == "w_login":
        return "POST", f"{W}/api/v1/auth/login", {"User-Agent": "bench-login"}, \
            {"email": d["email"], "password": PASSWORD}, ck
    if name == "w_me":
        return "GET", f"{W}/api/v1/auth/me", wh, None, ck
    if name == "w_sessions":
        return "GET", f"{W}/api/v1/me/sessions", wh, None, ck
    if name == "w_favorites":
        return "GET", f"{W}/api/v1/favorites/me", wh, None, ck
    if name == "w_mint_commerce":
        return "GET", f"{W}/api/v1/commerce/session-token", wh, None, ck
    if name == "w_mint_insar":
        return "GET", f"{W}/api/v1/insar/session-token", wh, None, ck
    if name == "w_insar_verify":
        return "GET", f"{W}/api/v1/insar/verify", ih, None, None
    if name == "c_feed":
        lat, lng = near()
        return "GET", f"{C}/api/v1/feed?lat={lat:.5f}&lng={lng:.5f}", ch, None, None
    if name == "c_search":
        lat, lng = near()
        return "GET", f"{C}/api/v1/search?q={rng.choice(WORDS)}&lat={lat:.5f}&lng={lng:.5f}", ch, None, None
    if name == "c_shop_profile":
        return "GET", f"{C}/api/v1/shops/{rng.choice(ctx['shops'])}/profile", ch, None, None
    if name == "c_storefront":
        return "GET", f"{C}/api/v1/sellers/{rng.choice(ctx['sellers'])}/storefront", ch, None, None
    if name == "c_saves":
        return "GET", f"{C}/api/v1/me/saves", ch, None, None
    if name == "c_save_toggle":
        return "POST", f"{C}/api/v1/listings/{rng.choice(ctx['listings'])}/save", ch, None, None
    if name == "c_shops_mine":
        s = rng.choice(ctx["seller_devices"])
        return "GET", f"{C}/api/v1/shops/mine", {"Authorization": f"Bearer {s['c']}"}, None, None
    if name == "c_orders":
        return "GET", f"{C}/api/v1/me/orders?role=buyer", ch, None, None
    aoi = rng.choice(list(INSAR_AOIS))
    (x0, y0, x1, y1), bid, nb = INSAR_AOIS[aoi]
    if name == "i_aois":
        return "GET", f"{I}/aois", ih, None, None
    if name == "i_bundle":
        return "GET", f"{I}/aoi/{aoi}/bundle", ih, None, None
    if name == "i_bundle_304":
        return "GET", f"{I}/aoi/{aoi}/bundle", {**ih, "If-None-Match": ctx["etags"].get(aoi, '"x"')}, None, None
    if name == "i_buildings":
        return "GET", f"{I}/buildings?aoi={aoi}&minlon={x0}&minlat={y0}&maxlon={x1}&maxlat={y1}", ih, None, None
    if name == "i_buildings_date":
        return "GET", (f"{I}/buildings/at-date?aoi={aoi}&minlon={x0}&minlat={y0}&maxlon={x1}"
                       f"&maxlat={y1}&obs_date=2025-06-01"), ih, None, None
    if name == "i_timeseries":
        return "GET", f"{I}/buildings/{bid + rng.randrange(0, nb)}/timeseries?aoi={aoi}", ih, None, None
    if name == "i_risk":
        return "GET", f"{I}/risk-summary?aoi={aoi}", ih, None, None
    if name == "a_introspect":
        return "POST", f"{A}/internal/auth/introspect", {"X-Service-Secret": ctx["commerce_secret"]}, \
            {"token": d["c"]}, None
    raise KeyError(name)


# ---- measurement helpers ---------------------------------------------------------------------

def parse_server_timing(value: str | None) -> dict:
    out: dict = {}
    if not value:
        return out
    for part in value.split(","):
        bits = [b.strip() for b in part.split(";")]
        for b in bits[1:]:
            k, _, v = b.partition("=")
            try:
                out[bits[0]] = float(v)
            except ValueError:
                pass
    return out


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, max(0, math.ceil(len(s) * p) - 1))], 2)


def summarize(samples: list[tuple], seconds: float, offered: int | None = None) -> dict:
    """samples: (status, client_ms, server_timing dict, bytes)."""
    client = [s[1] for s in samples]
    ok = [s for s in samples if isinstance(s[0], int) and s[0] < 500]
    app = [s[2]["app"] for s in samples if "app" in s[2]]
    authz = [s[2]["authz"] for s in samples if "authz" in s[2]]
    statuses: dict = {}
    for s in samples:
        statuses[str(s[0])] = statuses.get(str(s[0]), 0) + 1
    five = sum(v for k, v in statuses.items() if not k.isdigit() or int(k) >= 500)

    def mean(key):
        vals = [s[2][key] for s in samples if key in s[2]]
        return round(statistics.fmean(vals), 3) if vals else None
    out = {
        "requests": len(samples), "rps": round(len(samples) / seconds, 1) if seconds else None,
        "status": statuses, "error_5xx_or_transport": five,
        "error_rate": round(five / len(samples), 5) if samples else None,
        "client_ms": {"p50": pct(client, .5), "p95": pct(client, .95), "p99": pct(client, .99),
                      "max": round(max(client), 1) if client else None},
        "server_ms": {"p50": pct(app, .5), "p95": pct(app, .95), "p99": pct(app, .99)},
        "authz_ms": {"p50": pct(authz, .5), "p95": pct(authz, .95), "p99": pct(authz, .99),
                     "n": len(authz)} if authz else None,
        "per_request": {"db_ms": mean("db"), "db_statements": mean("dbq"), "pool_wait_ms": mean("pool"),
                        "pool_checkouts": mean("poolq"), "authz_calls": mean("authzq"),
                        "redis_ms": mean("redis"), "redis_cmds": mean("rq"),
                        "bytes": round(statistics.fmean([s[3] for s in samples]), 0) if samples else None},
        "threadpool_in_use_max": max((s[2].get("tp", 0) for s in samples), default=None),
        "ok_requests": len(ok),
    }
    if offered is not None:
        out["offered"] = offered
        out["achieved_ratio"] = round(len(samples) / offered, 3) if offered else None
    return out


# ---- process / host accounting ---------------------------------------------------------------

def _proc_table() -> dict[int, tuple[int, int]]:
    """pid → (ppid, cpu ticks incl. reaped children)."""
    out = {}
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            raw = open(f"/proc/{p}/stat").read()
        except OSError:
            continue
        rest = raw[raw.rfind(")") + 2:].split()
        out[int(p)] = (int(rest[1]), sum(int(x) for x in rest[11:15]))
    return out


def _cmdline(pid: int) -> str:
    try:
        return open(f"/proc/{pid}/cmdline").read().replace("\0", " ")
    except OSError:
        return ""


def _descendants(root: int, table: dict) -> set[int]:
    kids: dict[int, list[int]] = {}
    for pid, (ppid, _) in table.items():
        kids.setdefault(ppid, []).append(pid)
    out, todo = set(), [root]
    while todo:
        p = todo.pop()
        if p in table and p not in out:
            out.add(p)
            todo.extend(kids.get(p, []))
    return out


def _host_ticks() -> tuple[int, int]:
    vals = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    total = sum(vals[:8])
    idle = vals[3] + vals[4]
    return total, total - idle


def _pss_mb(pids) -> float:
    total = 0
    for pid in pids:
        try:
            for line in open(f"/proc/{pid}/smaps_rollup"):
                if line.startswith("Pss:"):
                    total += int(line.split()[1])
                    break
        except OSError:
            pass
    return round(total / 1024, 1)


class Accounting:
    """CPU (cores) and memory per component, host CPU, and foreign CPU, over one phase."""

    def __init__(self, stack: "Stack") -> None:
        self.stack = stack

    def groups(self, table) -> dict[str, set[int]]:
        g = {}
        for name, pid in self.stack.roots().items():
            g[name] = _descendants(pid, table)
        services = set().union(*g.values()) if g else set()
        g["loadgen"] = _descendants(os.getpid(), table) - services
        return g

    def snapshot(self) -> dict:
        table = _proc_table()
        groups = self.groups(table)
        return {"t": time.monotonic(), "host": _host_ticks(),
                "ticks": {k: sum(table[p][1] for p in v if p in table) for k, v in groups.items()},
                "pids": groups}

    def delta(self, a: dict, b: dict) -> dict:
        secs = max(1e-6, b["t"] - a["t"])
        cores = {k: round((b["ticks"].get(k, 0) - a["ticks"].get(k, 0)) / HZ / secs, 2) for k in b["ticks"]}
        host_busy = (b["host"][1] - a["host"][1]) / HZ / secs
        ours = sum(max(0, v) for v in cores.values())
        foreign = max(0.0, host_busy - ours)
        return {"cpu_cores": cores, "host_busy_cores": round(host_busy, 2),
                "host_cores": os.cpu_count(), "host_utilization": round(host_busy / os.cpu_count(), 3),
                "foreign_cores": round(foreign, 2), "contaminated": foreign > FOREIGN_CPU_LIMIT,
                "memory_pss_mb": {k: _pss_mb(v) for k, v in b["pids"].items()}}


class PgSampler(threading.Thread):
    """Peak / mean client connections per database while a phase runs."""

    def __init__(self, stack: "Stack") -> None:
        super().__init__(daemon=True)
        self.stack, self.samples, self.stop_evt = stack, {"weespas": [], "commerce": []}, threading.Event()
        # What ACTIVE backends are waiting on (pg_stat_activity.wait_event_type / wait_event):
        # Lock (row/table locks), LWLock (internal, e.g. WAL), IO, Client (idle in a transaction,
        # waiting for the application) — or nothing ("running"). Counted per sample.
        self.waits = {"weespas": {}, "commerce": {}}
        self.active = {"weespas": [], "commerce": []}

    def run(self) -> None:
        import psycopg2
        conns = {}
        for db, port in (("weespas", self.stack.ports["pg_auth"]), ("commerce", self.stack.ports["pg_app"])):
            try:
                c = psycopg2.connect(host="127.0.0.1", port=port, user="bench", dbname="postgres", connect_timeout=2)
                c.autocommit = True
                conns[db] = c
            except Exception:
                pass
        while not self.stop_evt.is_set():
            for db, c in conns.items():
                try:
                    with c.cursor() as cur:
                        cur.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = %s "
                                    "AND backend_type = 'client backend'", (db,))
                        self.samples[db].append(int(cur.fetchone()[0]))
                        cur.execute("SELECT state, coalesce(wait_event_type, 'running'), "
                                    "coalesce(wait_event, '') FROM pg_stat_activity WHERE datname = %s "
                                    "AND backend_type = 'client backend' AND state <> 'idle'", (db,))
                        rows = cur.fetchall()
                        self.active[db].append(len(rows))
                        for state, wtype, wev in rows:
                            key = f"{state}:{wtype}:{wev}" if wtype != "running" else f"{state}:running"
                            self.waits[db][key] = self.waits[db].get(key, 0) + 1
                except Exception:
                    pass
            time.sleep(0.2)
        for c in conns.values():
            c.close()

    def result(self) -> dict:
        out = {db: {"peak": max(v) if v else None, "mean": round(statistics.fmean(v), 1) if v else None}
               for db, v in self.samples.items()}
        for db in out:
            a = self.active[db]
            out[db]["non_idle_mean"] = round(statistics.fmean(a), 1) if a else None
            out[db]["non_idle_by_wait"] = dict(sorted(self.waits[db].items(), key=lambda kv: -kv[1])[:8])
        return out


def pg_xacts(stack: "Stack") -> dict:
    import psycopg2
    out = {}
    for db, port in (("weespas", stack.ports["pg_auth"]), ("commerce", stack.ports["pg_app"])):
        try:
            c = psycopg2.connect(host="127.0.0.1", port=port, user="bench", dbname="postgres", connect_timeout=2)
            c.autocommit = True
            with c.cursor() as cur:
                cur.execute("SELECT xact_commit, xact_rollback, tup_fetched FROM pg_stat_database "
                            "WHERE datname = %s", (db,))
                r = cur.fetchone()
            c.close()
            out[db] = {"commit": int(r[0]), "rollback": int(r[1]), "fetched": int(r[2])}
        except Exception:
            out[db] = None
    return out


# ---- the stack -------------------------------------------------------------------------------

def _pgbin() -> Path:
    return Path(sorted(Path("/usr/lib/postgresql").glob("*/bin"))[-1])


def _port_free(port: int) -> bool:
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


class Stack:
    def __init__(self, args) -> None:
        self.args = args
        self.tree = Path(args.tree).resolve()
        self.dir = Path(tempfile.mkdtemp(prefix="pe-pbench-"))
        self.procs: dict[str, subprocess.Popen] = {}
        self.specs: dict[str, tuple] = {}
        self.pgbin = _pgbin()
        base = args.port_base
        self.ports = {"redis": base, "pg_auth": base + 1, "pg_app": base + 2, "weespas": base + 3,
                      "commerce": base + 4, "insar": base + 5, "authority": base + 6}
        taken = [f"{k}:{p}" for k, p in self.ports.items() if not _port_free(p)]
        if taken:
            raise SystemExit(f"ports in use: {taken} — choose another --port-base")
        self.commerce_secret = secrets.token_urlsafe(32)
        self.insar_secret = secrets.token_urlsafe(32)
        self.has_authority_app = (self.tree / "weespas/authority_app.py").exists()
        self.dedicated = args.authority == "dedicated" and self.has_authority_app

    # bookkeeping for accounting: one root pid per component
    def roots(self) -> dict[str, int]:
        out = {name: p.pid for name, p in self.procs.items() if p.poll() is None}
        for name in ("pg_auth", "pg_app"):
            pidfile = self.dir / name / "postmaster.pid"
            try:
                out[name] = int(pidfile.read_text().split()[0])
            except (OSError, ValueError, IndexError):
                pass
        return out

    def spawn(self, name: str, argv, env: dict, cwd: Path) -> None:
        log = self.dir / f"{name}.log"
        if name == self.args.profile and self.args.profiler:
            # Launched UNDER the sampling profiler (ptrace_scope=1: only a parent may attach).
            extra = ["--idle", "--nonblocking"] if os.environ.get("BENCH_PY_SPY_IDLE") == "1" else []
            rate = "50" if extra else "250"   # where threads WAIT, sampled without pausing the process
            argv = [self.args.profiler, "record", "-r", rate, "-f", "raw", "--subprocesses", *extra,
                    "-o", Path(self.args.profile_out).resolve(), "--"] + list(argv)
        self.specs[name] = (argv, env, cwd)
        self.procs[name] = subprocess.Popen([str(a) for a in argv], env={**os.environ, **env}, cwd=cwd,
                                            stdout=log.open("a"), stderr=subprocess.STDOUT)

    def pg(self, name: str, action: str) -> None:
        data, port = self.dir / name, self.ports[name]
        if action == "init":
            subprocess.run([self.pgbin / "initdb", "-D", data, "-U", "bench", "--auth=trust",
                            "-E", "UTF8", "--locale=C"], check=True, capture_output=True)
            (self.dir / f"{name}-s").mkdir()
            action = "start"
        if action == "start":
            subprocess.run([self.pgbin / "pg_ctl", "-D", data, "-w", "-l", self.dir / f"{name}.log", "-o",
                            f"-p {port} -c listen_addresses=127.0.0.1 -k {self.dir / (name + '-s')} "
                            f"-c max_connections=300 -c shared_buffers=256MB -c fsync=on "
                            f"-c synchronous_commit=on", "start"], check=True, capture_output=True)
        elif action == "stop":
            subprocess.run([self.pgbin / "pg_ctl", "-D", data, "-m", "immediate", "stop"], capture_output=True)

    def _uvicorn(self, venv_python: Path, inner: str, port: int, workers: int, fast: bool) -> list:
        argv = [venv_python, "-m", "uvicorn", "pe_bench_timing:app", "--host", "127.0.0.1",
                "--port", port, "--no-access-log", "--log-level", "warning"]
        if workers > 1:
            argv += ["--workers", workers]
        if fast:
            argv += ["--loop", "uvloop", "--http", "httptools"]
        return argv

    def start(self) -> None:
        a, d, t = self.args, self.dir, self.tree
        root = d / "root"
        root.mkdir()
        (root / "PE").symlink_to(t)
        self.redis_argv = ["redis-server", "--port", self.ports["redis"], "--bind", "127.0.0.1",
                           "--save", "", "--appendonly", "no", "--dir", d]
        self.spawn("redis", self.redis_argv, {}, d)
        self.pg("pg_auth", "init")
        self.pg("pg_app", "init")
        subprocess.run([self.pgbin / "createdb", "-h", "127.0.0.1", "-p", str(self.ports["pg_auth"]),
                        "-U", "bench", "weespas"], check=True)
        subprocess.run([self.pgbin / "createdb", "-h", "127.0.0.1", "-p", str(self.ports["pg_app"]),
                        "-U", "bench", "commerce"], check=True)
        redis_url = f"redis://127.0.0.1:{self.ports['redis']}"
        self.outbox = d / "sms-outbox.jsonl"
        fast_pp = (":" + OVERLAY) if (a.fast_http and OVERLAY) else ""
        keys = t / "dev" / "keys"
        # A superset of every commit's settings: each version ignores the ones it does not know.
        self.wenv = {
            "PYTHONPATH": f"{root}:{HARNESS}{fast_pp}", "BENCH_INNER_APP": "PE.weespas.main:app",
            "APP_ENV": "test", "SMS_PROVIDER": "test_outbox", "SMS_TEST_OUTBOX_PATH": str(self.outbox),
            "COOKIE_SECURE": "false",
            "DATABASE_URL": f"postgresql+psycopg2://bench@127.0.0.1:{self.ports['pg_auth']}/weespas",
            "SECRET_KEY": secrets.token_urlsafe(48),
            "REDIS_URL": f"{redis_url}/0", "AUTH_EPOCH_REDIS_URL": f"{redis_url}/5",
            "CELERY_BROKER_URL": f"{redis_url}/1", "CELERY_RESULT_BACKEND": f"{redis_url}/1",
            "INSAR_JWT_PRIVATE_KEY_PATH": str(keys / "insar_jwt_private.pem"),
            "INSAR_JWT_PUBLIC_KEY_PATH": str(keys / "insar_jwt_public.pem"),
            "REVOCATION_WORKER_ENABLED": "true",
            "COMMERCE_INTROSPECTION_SECRET": self.commerce_secret,
            "INSAR_INTROSPECTION_SECRET": self.insar_secret,
            # Abuse limits keyed on the client IP: the load generator is one IP for thousands of
            # users, so they are lifted (their cost is still paid: the counters run in Redis).
            "AUTH_IP_ATTEMPT_MAX": "1000000000", "LOGIN_MAX_FAILURES": "1000000000",
            "OTP_SEND_COOLDOWN_S": "0", "OTP_SEND_MAX": "1000000", "OTP_IP_SEND_MAX": "1000000000",
            "OTP_MAX_FAILURES": "1000000",
        }
        (d / "wcwd").mkdir()
        subprocess.run([t / "weespas/.venv/bin/python", "-c",
                        "import PE.weespas.main; from PE.weespas.core.database import create_tables; create_tables()"],
                       env={**os.environ, **self.wenv}, cwd=d / "wcwd", check=True, capture_output=True)
        self.spawn("weespas", self._uvicorn(t / "weespas/.venv/bin/python", "", self.ports["weespas"],
                                            a.workers_weespas, a.fast_http), self.wenv, d / "wcwd")
        W = f"http://127.0.0.1:{self.ports['weespas']}"
        authority_url = W
        if self.dedicated:
            authority_url = f"http://127.0.0.1:{self.ports['authority']}"
            self.spawn("authority", self._uvicorn(t / "weespas/.venv/bin/python", "", self.ports["authority"],
                                                  a.authority_workers, a.fast_http),
                       {**self.wenv, "BENCH_INNER_APP": "PE.weespas.authority_app:app"}, d / "wcwd")
        (d / "ccwd").mkdir()
        self.cenv = {
            "PYTHONPATH": f"{root}:{HARNESS}{fast_pp}", "BENCH_INNER_APP": "PE.commerce.main:app",
            "COMMERCE_ENV": "development",
            "DATABASE_URL": f"postgresql+psycopg2://bench@127.0.0.1:{self.ports['pg_app']}/commerce",
            "COMMERCE_JWT_PUBLIC_KEY_PATH": str(keys / "insar_jwt_public.pem"),
            "REDIS_URL": f"{redis_url}/3", "COMMERCE_AUTH_EPOCH_REDIS_URL": f"{redis_url}/5",
            "WEESPAS_URL": W, "WEESPAS_AUTHORITY_URL": authority_url,
            "WEESPAS_INTROSPECTION_SECRET": self.commerce_secret,
        }
        self.spawn("commerce", self._uvicorn(t / "commerce/.venv/bin/python", "", self.ports["commerce"],
                                             a.workers_commerce, a.fast_http), self.cenv, d / "ccwd")
        backend = t / "InSAR-Final-main/backend"
        self.spawn("insar", self._uvicorn(backend / ".venv/bin/python", "", self.ports["insar"],
                                          a.workers_insar, False), {
            "PYTHONPATH": f"{backend}:{HARNESS}", "BENCH_INNER_APP": "app.main:app",
            "INSAR_ENV": "development", "INSAR_JWT_PUBLIC_KEY_PATH": str(keys / "insar_jwt_public.pem"),
            "INSAR_AUTH_EPOCH_REDIS_URL": f"{redis_url}/5",
            # Production runs the per-account limiter on Redis (deploy/insar.env.prod.example);
            # its cost is included, its limit lifted (one load generator = thousands of users).
            "REDIS_URL": f"{redis_url}/4", "INSAR_RATE_LIMIT": "1000000000",
            "INSAR_WEESPAS_URL": authority_url, "INSAR_WEESPAS_INTROSPECTION_SECRET": self.insar_secret,
        }, backend)
        self.urls = {"weespas": W, "commerce": f"http://127.0.0.1:{self.ports['commerce']}",
                     "insar": f"http://127.0.0.1:{self.ports['insar']}", "authority": authority_url}
        for name, url in (("weespas", f"{W}/health"), ("commerce", f"{self.urls['commerce']}/health"),
                          ("insar", f"{self.urls['insar']}/health"), ("authority", f"{authority_url}/health")):
            self.wait(name, url)
        # Pre-M3 Weespas: commerce / InSAR refuse until its worker has verified the Redis store.
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                if httpx.get(f"{W}/health/revocation", timeout=5).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
        for name, p in self.procs.items():
            if p.poll() is not None:
                raise SystemExit(f"{name} exited at startup; see {self.dir / name}.log")
        # Every worker must have survived ITS startup: a worker that fails (e.g. a schema race)
        # exits while the master and its siblings keep answering /health — the run would then
        # silently measure fewer processes than its topology says.
        time.sleep(2.0)
        table = _proc_table()
        want = {"weespas": a.workers_weespas, "commerce": a.workers_commerce, "insar": a.workers_insar,
                "authority": a.authority_workers}
        for name, n in want.items():
            if name in self.procs and n > 1:
                root = self.procs[name].pid
                kids = [pid for pid, (ppid, _) in table.items() if ppid == root and "spawn_main" in _cmdline(pid)]
                if len(kids) < n:
                    raise SystemExit(f"{name}: {len(kids)} of {n} workers alive after startup; "
                                     f"see {self.dir / name}.log")
        self.workers_alive = True

    def wait(self, name: str, url: str, tries: int = 240) -> None:
        for _ in range(tries):
            try:
                if httpx.get(url, timeout=2).status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        for n in self.procs:
            sys.stderr.write(f"--- {n}\n{(self.dir / (n + '.log')).read_text()[-2500:]}\n")
        raise SystemExit(f"{name} did not come up at {url}")

    def kill_tree(self, name: str) -> None:
        """SIGKILL a service and every process under it (master AND workers): a crashed host or
        container, not a polite stop. Killing only a uvicorn master leaves its workers serving."""
        p = self.procs.pop(name)
        pids = _descendants(p.pid, _proc_table())
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        p.wait(timeout=10)
        deadline = time.time() + 10
        while time.time() < deadline and any(os.path.exists(f"/proc/{pid}") and _proc_table().get(pid)
                                             for pid in pids if pid != p.pid):
            time.sleep(0.1)

    def restart(self, name: str, health: str) -> float:
        p = self.procs.pop(name)
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=30)
        t0 = time.monotonic()
        self.spawn(name, *self.specs[name])
        self.wait(name, health)
        return time.monotonic() - t0

    def stop(self) -> None:
        prof = self.procs.get(self.args.profile) if self.args.profiler else None
        if prof is not None and prof.poll() is None:
            # End the profiled service itself; the profiler then writes its output and exits.
            table = _proc_table()
            for pid, (ppid, _) in table.items():
                if ppid == prof.pid:
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            try:
                prof.wait(timeout=60)
            except subprocess.TimeoutExpired:
                prof.kill()
        for p in self.procs.values():
            try:
                p.send_signal(signal.SIGCONT)
                p.send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass
        for p in self.procs.values():
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
        self.pg("pg_auth", "stop")
        self.pg("pg_app", "stop")
        if self.args.keep_logs:
            Path(self.args.keep_logs).mkdir(parents=True, exist_ok=True)
            for f in self.dir.glob("*.log"):
                shutil.copy(f, self.args.keep_logs)
        shutil.rmtree(self.dir, ignore_errors=True)


# ---- fixtures --------------------------------------------------------------------------------

def code_for(stack: Stack, phone: str, seen: int = 0) -> str:
    for _ in range(200):
        if stack.outbox.exists():
            hits = [json.loads(l) for l in stack.outbox.read_text().splitlines() if l.strip()]
            hits = [h for h in hits if h.get("to") == phone]
            if len(hits) > seen:
                return hits[-1]["code"]
        time.sleep(0.05)
    raise AssertionError(f"no code for {phone}")


def register(stack: Stack, tag: str) -> dict:
    W = stack.urls["weespas"] + "/api/v1"
    phone = "+2547" + "".join(secrets.choice("0123456789") for _ in range(8))
    email = f"{tag}-{secrets.token_hex(4)}@bench.example"
    r = httpx.post(f"{W}/auth/register", json={"name": f"Bench {tag}", "email": email, "phone": phone,
                                               "password": PASSWORD}, timeout=30)
    assert r.status_code == 202, r.text
    v = httpx.post(f"{W}/auth/register/verify", json={"registration_id": r.json()["registration_id"],
                                                     "otp": code_for(stack, phone)}, timeout=30)
    assert v.status_code == 201, v.text
    return {"email": email, "token": v.json()["token"], "phone": phone}


def login(stack: Stack, email: str, agent: str = "bench") -> str:
    r = httpx.post(f"{stack.urls['weespas']}/api/v1/auth/login", json={"email": email, "password": PASSWORD},
                   headers={"User-Agent": agent}, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def device(stack: Stack, email: str, wtoken: str) -> dict:
    W = stack.urls["weespas"] + "/api/v1"
    h = {"Authorization": f"Bearer {wtoken}"}
    c = httpx.get(f"{W}/commerce/session-token", headers=h, timeout=30)
    i = httpx.get(f"{W}/insar/session-token", headers=h, timeout=30)
    assert c.status_code == 200 and i.status_code == 200, (c.text, i.text)
    import base64
    body = wtoken.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return {"email": email, "w": wtoken, "c": c.json()["token"], "i": i.json()["token"],
            "sid": claims.get("sid"), "sub": claims["sub"],
            "cookie": c.cookies.get("weespas_session") or secrets.token_hex(16)}


def build_fixtures(stack: Stack, args) -> dict:
    t0 = time.monotonic()
    accounts = [register(stack, f"acct{n}") for n in range(args.accounts)]
    devices = []
    for acc in accounts:
        devices.append(device(stack, acc["email"], acc["token"]))
        for k in range(args.devices - 1):
            devices.append(device(stack, acc["email"], login(stack, acc["email"], f"bench-device-{k}")))
    sellers = accounts[: max(1, args.accounts // 4)]
    seller_subs = sorted({d["sub"] for d in devices if d["email"] in {s["email"] for s in sellers}})
    seller_devices = [d for d in devices if d["sub"] in seller_subs]
    fx = subprocess.run(
        [stack.tree / "commerce/.venv/bin/python", HARNESS / "fixture_commerce.py", "--shops", str(args.shops),
         "--listings", str(args.listings_per_shop), "--sellers", json.dumps(seller_subs)],
        env={**os.environ, **stack.cenv, "PYTHONPATH": str(stack.dir / "root")}, cwd=stack.dir / "ccwd",
        capture_output=True, text=True, timeout=1800)
    if fx.returncode != 0:
        raise SystemExit("commerce fixture failed:\n" + fx.stderr[-3000:])
    shop_fx = json.loads(fx.stdout.strip().splitlines()[-1])
    rng = random.Random(11)
    with httpx.Client(timeout=30) as client:   # every device's account saves 10 listings
        for acc_dev in {d["sub"]: d for d in devices}.values():
            for lid in rng.sample(shop_fx["listings"], 10):
                client.post(f"{stack.urls['commerce']}/api/v1/listings/{lid}/save",
                            headers={"Authorization": f"Bearer {acc_dev['c']}"})
        etags = {}
        for aoi in INSAR_AOIS:
            r = client.get(f"{stack.urls['insar']}/aoi/{aoi}/bundle",
                           headers={"Authorization": f"Bearer {devices[0]['i']}"})
            etags[aoi] = r.headers.get("etag", '"none"')
    return {
        "urls": stack.urls, "devices": devices, "seller_devices": seller_devices,
        "shops": shop_fx["shops"], "sellers": shop_fx["sellers"], "listings": shop_fx["listings"],
        "etags": etags, "commerce_secret": stack.commerce_secret,
        "fixture": {"accounts": args.accounts, "devices_per_account": args.devices,
                    "sessions": len(devices), "seller_accounts": len(seller_subs),
                    "commerce": shop_fx["counts"], "towns": shop_fx["towns"],
                    "saves_per_account": 10, "seconds": round(time.monotonic() - t0, 1)},
    }


# ---- load generation -------------------------------------------------------------------------

async def _send(client: httpx.AsyncClient, req: tuple) -> tuple:
    method, url, headers, body, cookies = req
    t0 = time.perf_counter()
    try:
        r = await client.request(method, url, headers=headers, json=body, cookies=cookies)
        status, st, size = r.status_code, parse_server_timing(r.headers.get("server-timing")), len(r.content)
    except httpx.HTTPError as exc:
        status, st, size = type(exc).__name__, {}, 0
    return status, (time.perf_counter() - t0) * 1000, st, size


async def _closed_loop(name: str, ctx: dict, conc: int, duration: float, warmup: float,
                       timeout: float) -> list:
    samples: list = []
    limits = httpx.Limits(max_connections=conc, max_keepalive_connections=conc)
    async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
        start = time.perf_counter()
        measure_from, stop_at = start + warmup, start + warmup + duration

        async def worker(k: int) -> None:
            rng = random.Random(k * 7919 + 1)
            own = ctx.get("own_accounts", [])
            state = own[k] if own and k < len(own) else None    # shared: tokens carry over
            while time.perf_counter() < stop_at:
                if name == "w_revoke_device":            # untimed: a device to sign out
                    victim = await client.post(f"{ctx['urls']['weespas']}/api/v1/auth/login",
                                               json={"email": state["email"], "password": PASSWORD})
                    import base64
                    body = victim.json()["token"].split(".")[1]
                    sid = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["sid"]
                    req = ("DELETE", f"{ctx['urls']['weespas']}/api/v1/me/sessions/{sid}",
                           {"Authorization": f"Bearer {state['w']}"}, None, None)
                elif name == "w_revoke_all":
                    req = ("DELETE", f"{ctx['urls']['weespas']}/api/v1/me/sessions",
                           {"Authorization": f"Bearer {state['w']}"}, None, None)
                else:
                    req = build_request(name, ctx, rng)
                t0 = time.perf_counter()
                if name == "w_revoke_all":
                    # timed by hand: the answer carries the account's fresh token (the old is dead)
                    try:
                        r = await client.request(*req[:2], headers=req[2])
                        res = (r.status_code, (time.perf_counter() - t0) * 1000,
                               parse_server_timing(r.headers.get("server-timing")), len(r.content))
                        if r.status_code == 200:
                            state["w"] = r.json()["token"]
                    except httpx.HTTPError as exc:
                        res = (type(exc).__name__, (time.perf_counter() - t0) * 1000, {}, 0)
                else:
                    res = await _send(client, req)
                if t0 >= measure_from:
                    samples.append(res)
        await asyncio.gather(*(worker(k) for k in range(conc)))
    return samples


def _open_loop_proc(conn, mix: dict, ctx: dict, rate: float, duration: float, warmup: float,
                    seed: int, timeout: float, max_inflight: int) -> None:
    """One load-generator process: Poisson arrivals at `rate`; latency counted from the SCHEDULED
    send time, so a server that falls behind is charged for the queueing it causes."""
    async def run() -> dict:
        rng = random.Random(seed)
        names, weights = list(mix), list(mix.values())
        samples: dict[str, list] = {n: [] for n in names}
        dropped = 0
        inflight = 0
        limits = httpx.Limits(max_connections=max_inflight, max_keepalive_connections=max_inflight)
        async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
            loop_start = time.perf_counter()
            measure_from, stop_at = loop_start + warmup, loop_start + warmup + duration
            tasks = set()
            next_t = loop_start

            async def one(name: str, req: tuple, sched: float) -> None:
                nonlocal inflight
                inflight += 1
                try:
                    status, _, st, size = await _send(client, req)
                finally:
                    inflight -= 1
                if sched >= measure_from:
                    samples[name].append((status, (time.perf_counter() - sched) * 1000, st, size))
            offered = 0
            while True:
                next_t += rng.expovariate(rate)
                if next_t >= stop_at:
                    break
                delay = next_t - time.perf_counter()
                if delay > 0:
                    await asyncio.sleep(delay)
                name = rng.choices(names, weights)[0]
                if next_t >= measure_from:
                    offered += 1
                if inflight >= max_inflight:
                    if next_t >= measure_from:
                        dropped += 1
                        samples[name].append(("Dropped", 0.0, {}, 0))
                    continue
                t = asyncio.create_task(one(name, build_request(name, ctx, rng), next_t))
                tasks.add(t)
                t.add_done_callback(tasks.discard)
            if tasks:
                await asyncio.wait(tasks, timeout=timeout + 5)
        return {"samples": samples, "dropped": dropped, "offered": offered}
    conn.send(asyncio.run(run()))
    conn.close()


def open_loop(mix: dict, ctx: dict, rate: float, duration: float, warmup: float, procs: int,
              timeout: float = 15.0, max_inflight: int = 512) -> dict:
    pipes, ps = [], []
    spawn = mp.get_context("spawn")      # not fork: the phase's sampler thread is running
    for k in range(procs):
        a, b = spawn.Pipe(duplex=False)
        p = spawn.Process(target=_open_loop_proc, args=(b, mix, ctx, rate / procs, duration, warmup,
                                                     1000 + k, timeout, max_inflight // procs))
        p.start()
        pipes.append(a)
        ps.append(p)
    merged: dict[str, list] = {n: [] for n in mix}
    dropped = offered = 0
    for a, p in zip(pipes, ps):
        r = a.recv()
        p.join()
        for n, s in r["samples"].items():
            merged[n].extend(s)
        dropped += r["dropped"]
        offered += r["offered"]
    return {"by_journey": merged, "dropped": dropped, "offered": offered}


# ---- revocation probes (security under load) -------------------------------------------------

class RevocationProbe(threading.Thread):
    """Throughout a load phase: a fresh device signs in, is shown accepted by all three services,
    is signed out from a sibling device (DELETE /me/sessions/{sid}), and is then asked of all three
    services IMMEDIATELY and concurrently — the first decisions after the commit. Any 200 is a
    violation. The sibling must stay accepted (device isolation). Every 5th probe is account-wide
    (DELETE /me/sessions): the earlier tokens must all be refused, the fresh one accepted."""

    def __init__(self, stack: Stack, ctx: dict, accounts: list[dict], interval: float) -> None:
        super().__init__(daemon=True)
        self.stack, self.ctx, self.accounts, self.interval = stack, ctx, accounts, interval
        self.stop_evt = threading.Event()
        # violations: a REVOKED token accepted (200). legit_refused_401: a token that is NOT revoked
        # refused as revoked (cross-device interference). isolation_failures: a non-revoked token
        # not served for any reason (503 / transport under overload or an outage: availability).
        self.results = {"probes": 0, "account_wide": 0, "violations": [], "isolation_failures": [],
                        "legit_refused_401": [],
                        "post_revoke_status": {}, "pre_revoke_not_200": 0, "latency_ms": []}

    def _three(self, client, dev) -> list:
        U = self.ctx["urls"]
        reqs = [("GET", f"{U['weespas']}/api/v1/auth/me", {"Authorization": f"Bearer {dev['w']}"}),
                ("GET", f"{U['commerce']}/api/v1/me/saves", {"Authorization": f"Bearer {dev['c']}"}),
                ("GET", f"{U['insar']}/aois", {"Authorization": f"Bearer {dev['i']}"})]
        out = [None] * 3

        def go(k):
            m, u, h = reqs[k]
            try:
                out[k] = client.request(m, u, headers=h, timeout=15).status_code
            except httpx.HTTPError as exc:
                out[k] = type(exc).__name__
        ts = [threading.Thread(target=go, args=(k,)) for k in range(3)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        return out

    def run(self) -> None:
        n = 0
        with httpx.Client(timeout=15) as client:
            while not self.stop_evt.is_set():
                acc = self.accounts[n % len(self.accounts)]
                try:
                    keep = device(self.stack, acc["email"], acc["token"])
                    victim = device(self.stack, acc["email"], login(self.stack, acc["email"], "probe-victim"))
                except Exception as exc:          # the stack refusing under overload is not a violation
                    self.results.setdefault("setup_errors", []).append(type(exc).__name__)
                    n += 1
                    time.sleep(self.interval)
                    continue
                before = self._three(client, victim)
                if before != [200, 200, 200]:
                    self.results["pre_revoke_not_200"] += 1
                account_wide = n % 5 == 4
                t0 = time.perf_counter()
                if account_wide:
                    r = client.delete(f"{self.ctx['urls']['weespas']}/api/v1/me/sessions",
                                      headers={"Authorization": f"Bearer {keep['w']}"})
                else:
                    r = client.delete(f"{self.ctx['urls']['weespas']}/api/v1/me/sessions/{victim['sid']}",
                                      headers={"Authorization": f"Bearer {keep['w']}"})
                if r.status_code != 200:
                    self.results.setdefault("revoke_not_200", []).append(r.status_code)
                    n += 1
                    time.sleep(self.interval)
                    continue
                self.results["latency_ms"].append((time.perf_counter() - t0) * 1000)
                after = self._three(client, victim)
                for s in after:
                    self.results["post_revoke_status"][str(s)] = self.results["post_revoke_status"].get(str(s), 0) + 1
                if 200 in after:
                    self.results["violations"].append({"probe": n, "account_wide": account_wide, "after": after})
                if account_wide:
                    self.results["account_wide"] += 1
                    old = self._three(client, keep)          # its pre-sign-out tokens too
                    if 200 in old:
                        self.results["violations"].append({"probe": n, "old_tokens_of_signer": old})
                    acc["token"] = r.json()["token"]
                    fresh = device(self.stack, acc["email"], acc["token"])
                    got = self._three(client, fresh)
                    if got != [200, 200, 200]:
                        self.results["isolation_failures"].append({"probe": n, "fresh_token_after_signout": got})
                    if 401 in got:      # a token that is NOT revoked refused as revoked: interference
                        self.results["legit_refused_401"].append({"probe": n, "fresh_token_after_signout": got})
                else:
                    sib = self._three(client, keep)
                    if sib != [200, 200, 200] and not any(s == 503 for s in sib):
                        self.results["isolation_failures"].append({"probe": n, "sibling": sib})
                    if 401 in sib:
                        self.results["legit_refused_401"].append({"probe": n, "sibling": sib})
                self.results["probes"] += 1
                n += 1
                self.stop_evt.wait(self.interval)

    def summary(self) -> dict:
        r = dict(self.results)
        lat = r.pop("latency_ms")
        r["revoke_ms"] = {"p50": pct(lat, .5), "p95": pct(lat, .95), "max": round(max(lat), 1) if lat else None}
        return r


# ---- plans -----------------------------------------------------------------------------------

def measure(stack: Stack, fn, attempts: int = 3) -> tuple:
    """Run a phase on a quiet host; re-run it (up to `attempts`) if foreign CPU disturbed it.
    The kept result says how many attempts it took and what the rejected ones measured."""
    rejected = []
    for k in range(attempts):
        quiet = wait_quiet(stack)
        probe = _cpu_probe_ms()
        res, resources = _measure_once(stack, fn)
        resources["quiet_before"] = quiet
        # Single-core speed just before the phase (stack idle): turbo / thermal state is invisible
        # to the foreign-CPU check, so it is recorded per phase. Lower = faster.
        resources["cpu_probe_ms"] = probe
        if not resources["contaminated"] or k == attempts - 1:
            resources["attempt"] = k + 1
            resources["rejected_attempts_foreign_cores"] = rejected
            return res, resources
        rejected.append(resources["foreign_cores"])
        print(f"    (phase disturbed: {resources['foreign_cores']} foreign cores — re-running)", flush=True)


def _cpu_probe_ms() -> float:
    """Median of 5 timings of a fixed pure-Python loop (~25 ms on the dev host)."""
    out = []
    for _ in range(5):
        t0 = time.perf_counter()
        x = 0
        for i in range(400_000):
            x += i
        out.append((time.perf_counter() - t0) * 1000)
    return round(statistics.median(out), 2)


def _measure_once(stack: Stack, fn) -> tuple:
    acct = Accounting(stack)
    sampler = PgSampler(stack)
    x0 = pg_xacts(stack)
    sampler.start()
    s0 = acct.snapshot()
    res = fn()
    s1 = acct.snapshot()
    sampler.stop_evt.set()
    sampler.join(5)
    x1 = pg_xacts(stack)
    resources = acct.delta(s0, s1)
    resources["pg_connections"] = sampler.result()
    resources["pg_xacts"] = {db: (None if not x0.get(db) or not x1.get(db) else
                                  {k: x1[db][k] - x0[db][k] for k in x0[db]}) for db in x0}
    return res, resources


def plan_journeys(stack: Stack, ctx: dict, args, out: dict) -> None:
    names = args.journeys.split(",") if args.journeys else list(JOURNEYS)
    if not (stack.tree / "weespas/routers/internal_auth.py").exists():
        names = [n for n in names if n != "a_introspect"]
    for name in names:
        if name in ("w_revoke_device", "w_revoke_all"):
            need = max(int(c) for c in args.conc.split(","))
            have = ctx.setdefault("own_accounts", [])
            while len(have) < need:
                acc = register(stack, f"rv{len(have)}")
                have.append({"email": acc["email"], "w": acc["token"]})
        for conc in [int(c) for c in args.conc.split(",")]:
            if name in ("w_login", "w_revoke_device", "w_revoke_all") and conc > 16 and not args.heavy_auth_c64:
                continue      # bcrypt-bound: c16 already saturates; c64 only on request
            key = f"journey/{name}/c{conc}"
            samples, res = measure(stack, lambda: asyncio.run(
                _closed_loop(name, ctx, conc, args.duration, args.warmup, args.timeout)))
            r = summarize(samples, args.duration)
            r["resources"] = res
            r["sent_including_warmup"] = r["requests"] * (args.duration + args.warmup) / args.duration
            x = res["pg_xacts"]
            for db in ("weespas", "commerce"):
                if x.get(db) and r["requests"]:
                    r.setdefault("db_xacts_per_request", {})[db] = round(
                        (x[db]["commit"] + x[db]["rollback"]) / r["sent_including_warmup"], 2)
            out["phases"][key] = r
            print(f"[{key}] {r['rps']} rps  client p50/95/99 {r['client_ms']['p50']}/{r['client_ms']['p95']}/"
                  f"{r['client_ms']['p99']}  server {r['server_ms']['p50']}/{r['server_ms']['p95']}/"
                  f"{r['server_ms']['p99']}  authz {(r['authz_ms'] or {}).get('p50')}  {r['status']}"
                  f"  foreign {res['foreign_cores']}{' CONTAMINATED' if res['contaminated'] else ''}", flush=True)


def _mixed_phase(stack, ctx, args, rate: float, seconds: float, mix: dict, probes: bool) -> dict:
    probe = None
    if probes:
        probe = RevocationProbe(stack, ctx, ctx["probe_accounts"], args.probe_interval)
        probe.start()
    raw, res = measure(stack, lambda: open_loop(mix, ctx, rate, seconds, args.warmup, args.loadgen_procs,
                                                timeout=args.timeout))
    if probe:
        probe.stop_evt.set()
        probe.join(60)
    allsamples = [s for v in raw["by_journey"].values() for s in v]
    r = summarize(allsamples, seconds, raw["offered"])
    r["offered_rps"] = rate
    r["dropped_by_loadgen"] = raw["dropped"]
    r["by_journey"] = {n: summarize(s, seconds) for n, s in raw["by_journey"].items() if s}
    classes: dict[str, list] = {}
    for n, v in raw["by_journey"].items():
        classes.setdefault(journey_class(n), []).extend(v)
    r["by_class"] = {c: summarize(v, seconds) for c, v in classes.items() if v}
    r["by_service"] = {}
    for svc in ("weespas", "commerce", "insar"):
        ss = [s for n, v in raw["by_journey"].items() if JOURNEYS[n][0] == svc for s in v]
        if ss:
            r["by_service"][svc] = summarize(ss, seconds)
    r["resources"] = res
    if probe:
        r["revocation_probes"] = probe.summary()
    return r


def _slo(r: dict) -> dict:
    """Premium targets (RESULTS.md) on the ORDINARY class: server p50 ≤ 100 / p95 ≤ 200 / p99 ≤ 500
    ms; every expensive class within its own p95 budget; unexpected 5xx (and transport errors)
    < 0.1 % over ALL requests; the load actually served (≥ 97 % of offered)."""
    o = (r.get("by_class") or {}).get("ordinary") or r
    s = o["server_ms"]
    out = {"ordinary_p50": s["p50"] is not None and s["p50"] <= 100,
           "ordinary_p95": s["p95"] is not None and s["p95"] <= 200,
           "ordinary_p99": s["p99"] is not None and s["p99"] <= 500,
           "errors": (r["error_rate"] or 0) < 0.001,
           "served": (r.get("achieved_ratio") or 0) >= 0.97}
    budgets = {}
    for name, (cls, ms) in EXPENSIVE.items():
        budgets[cls] = min(ms, budgets.get(cls, ms))
    for cls, ms in budgets.items():
        c = (r.get("by_class") or {}).get(cls)
        if c:
            out[f"budget:{cls}"] = c["server_ms"]["p95"] is not None and c["server_ms"]["p95"] <= ms
    return out


def _mix_for(stack) -> dict:
    mix = dict(MIX)
    return mix


def plan_ramp(stack, ctx, args, out) -> None:
    mix = _mix_for(stack)
    for rate in [float(x) for x in args.ramp.split(",")]:
        key = f"ramp/{rate:g}rps"
        r = _mixed_phase(stack, ctx, args, rate, args.ramp_duration, mix, probes=False)
        r["slo"] = _slo(r)
        out["phases"][key] = r
        res = r["resources"]
        print(f"[{key}] served {r['rps']} rps ({r['achieved_ratio']})  server p50/95/99 "
              f"{r['server_ms']['p50']}/{r['server_ms']['p95']}/{r['server_ms']['p99']}  client p99 "
              f"{r['client_ms']['p99']}  err {r['error_rate']}  cpu {res['host_busy_cores']}/{res['host_cores']} "
              f"foreign {res['foreign_cores']}  slo {all(r['slo'].values())}", flush=True)
        if (r["error_rate"] or 0) > 0.05 or (r["achieved_ratio"] or 0) < 0.8:
            break


def plan_scenario(stack, ctx, args, out) -> None:
    mix = _mix_for(stack)
    for spec in args.scenario.split(","):
        label, _, rest = spec.partition("=")
        rate, _, secs = rest.partition(":")
        key = f"scenario/{label}"
        r = _mixed_phase(stack, ctx, args, float(rate), float(secs), mix, probes=args.probes)
        r["slo"] = _slo(r)
        out["phases"][key] = r
        res = r["resources"]
        pr = r.get("revocation_probes") or {}
        print(f"[{key} @ {rate} rps × {secs}s] served {r['rps']} ({r['achieved_ratio']})  server p50/95/99 "
              f"{r['server_ms']['p50']}/{r['server_ms']['p95']}/{r['server_ms']['p99']}  err {r['error_rate']} "
              f"cpu {res['host_busy_cores']} foreign {res['foreign_cores']}  probes {pr.get('probes')} "
              f"violations {len(pr.get('violations', []))}  slo {r['slo']}", flush=True)


def plan_outage(stack, ctx, args, out) -> None:
    """Failures injected while the mixed workload runs at `--outage-rate`: each event is timed and
    every request is recorded, then service recovery is measured (time to first 200 everywhere)."""
    mix = _mix_for(stack)
    rate = args.outage_rate
    results = {}

    def during(label: str, inject, recover, hold: float):
        box = {}

        def load():
            box["r"] = _mixed_phase(stack, ctx, args, rate, hold + 12, mix, probes=args.probes)
        th = threading.Thread(target=load)
        th.start()
        time.sleep(args.warmup + 4)
        t_inject = time.monotonic()
        inject()
        time.sleep(hold)
        t_rec = time.monotonic()
        recover()
        # time until every service answers a live device 200 again
        dev = ctx["devices"][0]
        U = ctx["urls"]
        first_ok = None
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                codes = [httpx.get(f"{U['weespas']}/api/v1/auth/me", headers={"Authorization": f"Bearer {dev['w']}"},
                                   timeout=5).status_code,
                         httpx.get(f"{U['commerce']}/api/v1/me/saves", headers={"Authorization": f"Bearer {dev['c']}"},
                                   timeout=5).status_code,
                         httpx.get(f"{U['insar']}/aois", headers={"Authorization": f"Bearer {dev['i']}"},
                                   timeout=5).status_code]
            except httpx.HTTPError:
                codes = []
            if codes == [200, 200, 200]:
                first_ok = time.monotonic() - t_rec
                break
            time.sleep(0.1)
        th.join()
        r = box["r"]
        r["event"] = {"injected_after_s": round(t_inject, 1), "held_s": hold,
                      "recovery_to_all_200_s": None if first_ok is None else round(first_ok, 2)}
        results[label] = r
        pr = r.get("revocation_probes") or {}
        print(f"[outage/{label}] recovery {r['event']['recovery_to_all_200_s']}s  status {r['status']}  "
              f"client max {r['client_ms']['max']} ms  probes {pr.get('probes')} violations "
              f"{len(pr.get('violations', []))}", flush=True)

    W = stack.urls["weespas"]
    during("pg_auth_stopped", lambda: stack.pg("pg_auth", "stop"), lambda: stack.pg("pg_auth", "start"), 8)
    during("pg_app_stopped", lambda: stack.pg("pg_app", "stop"), lambda: stack.pg("pg_app", "start"), 8)
    during("redis_killed", lambda: stack.kill_tree("redis"),
           lambda: stack.spawn("redis", stack.redis_argv, {}, stack.dir), 8)
    if stack.dedicated:
        during("authority_killed", lambda: stack.kill_tree("authority"),
               lambda: stack.spawn("authority", *stack.specs["authority"]), 6)

    def lock_users():
        import psycopg2
        c = psycopg2.connect(host="127.0.0.1", port=stack.ports["pg_auth"], user="bench", dbname="weespas")
        c.cursor().execute("LOCK TABLE users IN ACCESS EXCLUSIVE MODE")
        results["_lock"] = c

    def unlock():
        c = results.pop("_lock")
        c.rollback()
        c.close()
    during("users_locked", lock_users, unlock, 6)
    out["phases"]["outage"] = results


# ---- main ------------------------------------------------------------------------------------

def host_lock():
    """Take every host benchmark lock (blocking: the kernel queues waiters fairly). A campaign
    driver that already holds them for all its runs (`flock`, see RESULTS.md) sets
    BENCH_LOCK_HELD=1 so its runs do not wait on their own parent."""
    if os.environ.get("BENCH_LOCK_HELD") == "1":
        return [], 0.0
    fds, t0 = [], time.monotonic()
    for path in LOCK_PATHS:
        fd = open(path, "a+")
        fcntl.flock(fd, fcntl.LOCK_EX)
        fds.append(fd)
    fds[-1].seek(0)
    fds[-1].truncate()
    fds[-1].write(json.dumps({"pid": os.getpid(), "argv": sys.argv, "since": time.time()}))
    fds[-1].flush()
    return fds, round(time.monotonic() - t0, 1)


def wait_quiet(stack: "Stack", max_wait: float = 300.0) -> float:
    """Block until processes outside this run use < QUIET_CPU cores (2 s samples)."""
    acct, t0 = Accounting(stack), time.monotonic()
    while True:
        a = acct.snapshot()
        time.sleep(2.0)
        foreign = acct.delta(a, acct.snapshot())["foreign_cores"]
        if foreign < QUIET_CPU or time.monotonic() - t0 > max_wait:
            return round(foreign, 2)


def env_record(stack: Stack, args) -> dict:
    def ver(py, mod):
        r = subprocess.run([py, "-c", f"import {mod}; print({mod}.__version__)"], capture_output=True, text=True)
        return r.stdout.strip() or None
    t = stack.tree
    return {
        "tree": str(t), "git": subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                                              capture_output=True, text=True).stdout.strip(),
        "cpu": next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), None),
        "cpus": os.cpu_count(), "mem_mb": int(next(l.split()[1] for l in open("/proc/meminfo")
                                                  if l.startswith("MemTotal"))) // 1024,
        "kernel": os.uname().release, "python": sys.version.split()[0],
        "postgres": subprocess.run([stack.pgbin / "postgres", "--version"], capture_output=True, text=True).stdout.strip(),
        "uvicorn_weespas": ver(t / "weespas/.venv/bin/python", "uvicorn"),
        "uvicorn_insar": ver(t / "InSAR-Final-main/backend/.venv/bin/python", "uvicorn"),
        "topology": {"weespas_workers": args.workers_weespas, "commerce_workers": args.workers_commerce,
                     "insar_workers": args.workers_insar,
                     "authority": "dedicated" if stack.dedicated else "main-app",
                     "authority_workers": args.authority_workers if stack.dedicated else None,
                     "fast_http": bool(args.fast_http and OVERLAY)},
        "pg": "fsync=on synchronous_commit=on shared_buffers=256MB max_connections=300",
        "loadgen": f"same host, python httpx asyncio, {args.loadgen_procs} process(es) for open loop",
        "loadavg_at_start": os.getloadavg(),
        "cpu_calibration": _calibrate(),
    }


def _calibrate() -> dict:
    """Single-core speed when the run starts (laptop turbo / thermal state differs between runs):
    one bcrypt-12 hash and a fixed pure-Python loop. Comparable across runs on this host."""
    import bcrypt
    t0 = time.perf_counter()
    bcrypt.hashpw(b"calibration", bcrypt.gensalt(12))
    t1 = time.perf_counter()
    x = 0
    for i in range(3_000_000):
        x += i
    return {"bcrypt12_ms": round((t1 - t0) * 1000, 1), "py_loop_3m_ms": round((time.perf_counter() - t1) * 1000, 1)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", default="")
    ap.add_argument("--tree", default=str(REPO))
    ap.add_argument("--port-base", type=int, default=22000)
    ap.add_argument("--plan", default="journeys")
    ap.add_argument("--journeys", default="")
    ap.add_argument("--conc", default="1,16,64")
    ap.add_argument("--duration", type=float, default=8.0)
    ap.add_argument("--warmup", type=float, default=2.0)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--heavy-auth-c64", action="store_true")
    ap.add_argument("--ramp", default="25,50,100,150,200,250,300,400")
    ap.add_argument("--ramp-duration", type=float, default=20.0)
    ap.add_argument("--scenario", default="")
    ap.add_argument("--probes", action="store_true")
    ap.add_argument("--probe-interval", type=float, default=1.0)
    ap.add_argument("--outage-rate", type=float, default=60.0)
    ap.add_argument("--loadgen-procs", type=int, default=2)
    ap.add_argument("--accounts", type=int, default=40)
    ap.add_argument("--devices", type=int, default=3)
    ap.add_argument("--shops", type=int, default=1200)
    ap.add_argument("--listings-per-shop", type=int, default=5)
    ap.add_argument("--workers-weespas", type=int, default=1)
    ap.add_argument("--workers-commerce", type=int, default=1)
    ap.add_argument("--workers-insar", type=int, default=1)
    ap.add_argument("--authority", choices=["main", "dedicated"], default="main")
    ap.add_argument("--authority-workers", type=int, default=1)
    ap.add_argument("--fast-http", action="store_true")
    ap.add_argument("--keep-logs", default="")
    ap.add_argument("--profile", default="", help="service to run under py-spy (weespas|commerce|insar|authority)")
    ap.add_argument("--profiler", default=os.environ.get("BENCH_PY_SPY", ""))
    ap.add_argument("--profile-out", default="profile.txt")
    args = ap.parse_args()
    if args.fast_http and not OVERLAY:
        raise SystemExit("--fast-http needs BENCH_FAST_HTTP_OVERLAY (a dir with uvloop + httptools)")

    lock, waited = host_lock()
    print(f"host benchmark lock taken (waited {waited}s)", flush=True)
    stack = Stack(args)
    out: dict = {"label": args.label, "plan": args.plan, "lock_waited_s": waited, "phases": {}}
    t0 = time.monotonic()
    try:
        stack.start()
        out["env"] = env_record(stack, args)
        ctx = build_fixtures(stack, args)
        out["fixture"] = ctx.pop("fixture")
        print(f"fixture ready: {json.dumps(out['fixture'])}", flush=True)
        if "scenario" in args.plan or "outage" in args.plan:
            ctx["probe_accounts"] = [register(stack, f"probe{k}") for k in range(4)]
        for plan in args.plan.split(","):
            {"journeys": plan_journeys, "ramp": plan_ramp, "scenario": plan_scenario,
             "outage": plan_outage}[plan](stack, ctx, args, out)
    finally:
        out["seconds"] = round(time.monotonic() - t0, 1)
        Path(args.out).write_text(json.dumps(out, indent=1, default=str))
        stack.stop()
        for fd in lock:
            fd.close()
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
