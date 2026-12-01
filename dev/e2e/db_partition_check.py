#!/usr/bin/env python3
"""A database that VANISHES (no reset: host crash, VM freeze, network partition, failover) must
not hold a request: every pool of Weespas and commerce turns it into an error within seconds.

Runs the services' REAL engine factories against a throwaway PostgreSQL, inside an unprivileged
user + network namespace so `tc netem` can drop 100% of the packets on loopback without root:

    unshare -rn weespas/.venv/bin/python  dev/e2e/db_partition_check.py --service weespas
    unshare -rn commerce/.venv/bin/python dev/e2e/db_partition_check.py --service commerce

Two shapes, for each engine, on connections ESTABLISHED before the loss starts:
  sent-after   the query (or the pool's pre-ping) goes out after the database vanished
  in-flight    the database vanishes while the query waits for its answer
Exit 0 iff every case ended in an error within BOUND_S. (Before the fix: both blocked > 45 s —
the TCP retransmission timeout is ~15 min — dev/bench/RESULTS.md.)
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pgbin import pg_bin  # noqa: E402

BIN = pg_bin()          # the server of this run (PE_PG_BIN), else the newest directory that holds a server
AS_USER = ["unshare", "--user", "--map-user=1001", "--map-group=1001", "--"]   # postgres refuses root
PORT = 25432
BOUND_S = 10.0


def sh(*a, **kw):
    return subprocess.run([str(x) for x in a], check=True, capture_output=True, **kw)


_ROOTS: list[Path] = []


def engines(service: str, url: str) -> dict:
    root = Path(tempfile.mkdtemp(prefix="pck-root"))
    _ROOTS.append(root)
    (root / "PE").symlink_to(REPO)
    sys.path.insert(0, str(root))
    os.environ["DATABASE_URL"] = url
    if service == "weespas":
        os.environ.setdefault("SECRET_KEY", "k" * 48)
        os.environ.setdefault("APP_ENV", "test")
        from PE.weespas.core.database import make_authority_engine, make_request_engine
        return {"weespas request pool": make_request_engine(url),
                "weespas authority pool": make_authority_engine(url)}
    from PE.commerce.core.database import engine
    return {"commerce pool": engine}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--service", choices=["weespas", "commerce"], required=True)
    args = ap.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("run inside `unshare -rn`")
    sh("ip", "link", "set", "lo", "up")
    d = Path(tempfile.mkdtemp(prefix="pck"))
    os.chmod(d, 0o777)
    sh(*AS_USER, BIN / "initdb", "-D", d / "data", "-U", "t", "--auth=trust")
    sh(*AS_USER, BIN / "pg_ctl", "-D", d / "data", "-w", "-l", d / "log", "-o",
       f"-p {PORT} -c listen_addresses=127.0.0.1 -k {d}", "start")
    sh(*AS_USER, BIN / "createdb", "-h", "127.0.0.1", "-p", PORT, "-U", "t", "db")
    failed = []
    try:
        from sqlalchemy import text
        engs = engines(args.service, f"postgresql+psycopg2://t@127.0.0.1:{PORT}/db")
        for shape, sql, pre in (("sent-after", "SELECT 1", 0.0), ("in-flight", "SELECT pg_sleep(1.5)", 0.3)):
            for e in engs.values():                      # pooled, established connections
                with e.connect() as c:
                    c.execute(text("SELECT 1"))
            res = {}

            def go(name, eng):
                t0 = time.monotonic()
                try:
                    with eng.connect() as c:
                        c.execute(text(sql))
                    res[name] = ("ANSWERED", time.monotonic() - t0)
                except Exception as exc:
                    res[name] = (type(exc).__name__, time.monotonic() - t0)
            ts = [threading.Thread(target=go, args=kv, daemon=True) for kv in engs.items()]
            if pre:
                for t in ts:
                    t.start()
                time.sleep(pre)
            sh("tc", "qdisc", "add", "dev", "lo", "root", "netem", "loss", "100%")
            if not pre:
                for t in ts:
                    t.start()
            for t in ts:
                t.join(45)
            subprocess.run(["tc", "qdisc", "del", "dev", "lo", "root"], capture_output=True)
            for name in engs:
                r = res.get(name)
                ok = r is not None and r[0] != "ANSWERED" and r[1] < BOUND_S
                if not ok:
                    failed.append((name, shape))
                print(f"  {'✓' if ok else '✗'} {name:24s} {shape:10s} → " +
                      (f"{r[0]} after {r[1]:.1f}s" if r else "STILL BLOCKED after 45 s"), flush=True)
            for e in engs.values():
                e.dispose()
            time.sleep(1)
    finally:
        subprocess.run(["tc", "qdisc", "del", "dev", "lo", "root"], capture_output=True)
        subprocess.run(AS_USER + [str(BIN / "pg_ctl"), "-D", str(d / "data"), "-m", "immediate", "stop"],
                       capture_output=True)
        shutil.rmtree(d, ignore_errors=True)
        for root in _ROOTS:                              # holds only a symlink to the repo
            shutil.rmtree(root, ignore_errors=True)
    print(f"{'PASS' if not failed else 'FAIL'}: vanished database → error within {BOUND_S:.0f}s on every pool")
    sys.stdout.flush()
    os._exit(1 if failed else 0)                         # daemon threads may still be blocked


if __name__ == "__main__":
    main()
