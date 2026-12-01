#!/usr/bin/env python3
"""Every worker of every instance runs the startup schema work at once; none may fail.

`uvicorn --workers N` (and a rolling deploy) starts N processes that each run Weespas'
`create_tables()` / commerce's `create_tables()` in their startup handler. On a database missing a
table, concurrent `create_all` races on PostgreSQL's catalog (UniqueViolation on pg_type) and the
losing worker exits — nothing restarts it, so the service silently runs on fewer workers
(dev/bench/RESULTS.md). This starts `--workers` processes per service against a FRESH throwaway
PostgreSQL+PostGIS database, releases them at the same instant (a wall-clock barrier after their
imports), and requires every one to exit 0. `--trials` repeats it on a new database each time.

    weespas/.venv/bin/python dev/e2e/concurrent_startup_check.py [--tree <repo>] [--workers 4] [--trials 3]
"""
from __future__ import annotations

import argparse
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pgbin import pg_bin  # noqa: E402

BIN = pg_bin()          # the server of this run (PE_PG_BIN), else the newest directory that holds a server
WORKER = r'''
import os, sys, time
sys.path.insert(0, os.environ["PE_ROOT"])
if os.environ["SERVICE"] == "weespas":
    import PE.weespas.main  # noqa: F401  (registers every model)
    from PE.weespas.core.database import create_tables
else:
    from PE.commerce.core.database import create_tables
delay = float(os.environ["START_AT"]) - time.time()
if delay > 0:
    time.sleep(delay)
create_tables()
'''


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--trials", type=int, default=3)
    a = ap.parse_args()
    tree = Path(a.tree).resolve()
    work = Path(tempfile.mkdtemp(prefix="pe-csc-"))
    (work / "root").mkdir()
    (work / "root" / "PE").symlink_to(tree)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    subprocess.run([BIN / "initdb", "-D", work / "data", "-U", "t", "--auth=trust"], check=True, capture_output=True)
    subprocess.run([BIN / "pg_ctl", "-D", work / "data", "-w", "-l", work / "log", "-o",
                    f"-p {port} -c listen_addresses=127.0.0.1 -k {work} -c max_connections=200", "start"],
                   check=True, capture_output=True)
    failures = 0
    try:
        for service, py in (("weespas", tree / "weespas/.venv/bin/python"),
                            ("commerce", tree / "commerce/.venv/bin/python")):
            for trial in range(a.trials):
                db = f"{service}_{trial}"
                subprocess.run([BIN / "createdb", "-h", "127.0.0.1", "-p", str(port), "-U", "t", db], check=True)
                env = {"PE_ROOT": str(work / "root"), "SERVICE": service, "START_AT": str(time.time() + 8),
                       "DATABASE_URL": f"postgresql+psycopg2://t@127.0.0.1:{port}/{db}",
                       "SECRET_KEY": "k" * 48, "APP_ENV": "test", "COMMERCE_ENV": "development",
                       "PATH": "/usr/bin:/bin"}
                procs = [subprocess.Popen([py, "-c", WORKER], env=env, cwd=work, stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, text=True) for _ in range(a.workers)]
                outs = [p.communicate(timeout=180)[0] for p in procs]
                codes = [p.returncode for p in procs]
                bad = [i for i, c in enumerate(codes) if c != 0]
                failures += bool(bad)
                why = ""
                if bad:
                    last = [l for l in outs[bad[0]].splitlines() if l.strip()][-1:]
                    why = f"  — {last[0][:150] if last else ''}"
                print(f"  {'✓' if not bad else '✗'} {service:8s} trial {trial + 1}: {a.workers} concurrent startups, "
                      f"exit codes {codes}{why}", flush=True)
    finally:
        subprocess.run([BIN / "pg_ctl", "-D", work / "data", "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(work, ignore_errors=True)
    print("PASS" if not failures else f"FAIL ({failures} trial(s) lost a worker at startup)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
