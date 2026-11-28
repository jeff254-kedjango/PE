"""Shared plumbing of the M5.1 acceptance and benchmark scripts (dev/m5): disposable PostgreSQL + PostGIS clusters
(never a developer's or a live database), a record of the environment, and percentile helpers.

Run from the repository root with the twin virtualenv and `PE` importable:

    PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=..
    $PY dev/m5/migration_acceptance.py --out EVIDENCE_DIR
    $PY dev/m5/import_benchmark.py     --run-dir SAMPLE_OR_RUN_DIR --out EVIDENCE_DIR [--work WORK_DIR]
    $PY dev/m5/identity_benchmark.py   --run-dir SAMPLE_OR_RUN_DIR --out EVIDENCE_DIR [--work WORK_DIR]
    $PY dev/m5/security_acceptance.py  --out EVIDENCE_DIR                      (M5.1b)
    $PY dev/m5/compare_import.py       --run-dir SAMPLE_DIR --baseline-rev REV --out EVIDENCE_DIR   (M5.1b: this tree vs a commit)
    $PY dev/m5/fullscale_audit.py      --run-dir M4_RUN_DIR --evidence OLD_EVIDENCE_DIR --out EVIDENCE_DIR   (M5.1b, read-only)

Everything is written under --out / --work: outside the repository, or under its ignored `.ci-work/` directory
(M5.1b evidence: `.ci-work/m5-1b/`) — and always outside the M4 data.
Results of a developer machine are labelled DEV (05 §1.2): they are measurements, never SRV-REF acceptance.
"""
from __future__ import annotations

import json
import math
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from sqlalchemy import text

from PE.ops.db import privileges as P
from PE.twin.tests import conftest as C

REPO = Path(__file__).resolve().parents[2]
# Durable, production-like settings for measurements (the test suite's clusters run with fsync off).
BENCH_SETTINGS = {"fsync": "on", "synchronous_commit": "on", "full_page_writes": "on", "shared_buffers": "2GB",
                  "work_mem": "32MB", "maintenance_work_mem": "256MB", "max_wal_size": "4GB", "checkpoint_timeout": "5min",
                  "max_connections": "100", "autovacuum": "on"}


class BenchCluster(C.Cluster):
    """A throwaway cluster with explicit settings, in a directory of the caller's choosing."""

    def __init__(self, root: Path, settings: dict | None = None):
        self.bin = C.pg_bin()
        if self.bin is None:
            raise SystemExit("no PostgreSQL server binaries with PostGIS (set PE_PG_BIN)")
        root.mkdir(parents=True, exist_ok=True)
        self.dir = Path(tempfile.mkdtemp(prefix="pg", dir=root))
        self.port = C.free_port()
        self.superuser = "pgbench"
        self.settings = dict(BENCH_SETTINGS if settings is None else settings)

    @classmethod
    def attach(cls, directory: Path, port: int, settings: dict | None = None) -> "BenchCluster":
        """An existing (stopped) cluster left by an earlier script run with --keep; `restart()` starts it again."""
        self = cls.__new__(cls)
        self.bin = C.pg_bin()
        self.dir, self.port, self.superuser = Path(directory), int(port), "pgbench"
        self.settings = dict(BENCH_SETTINGS if settings is None else settings)
        return self

    def restart(self):
        opts = f"-p {self.port} -c listen_addresses=127.0.0.1 -k {self.dir} -c password_encryption=scram-sha-256 " + \
            " ".join(f"-c {k}={v}" for k, v in self.settings.items())
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-w", "-l", self.dir / "log", "-o", opts, "start"],
                       check=True, capture_output=True)
        return self

    def start(self):
        subprocess.run([self.bin / "initdb", "-D", self.dir / "data", "-U", self.superuser, "--auth=trust", "-E", "UTF8",
                        "--locale=C"], check=True, capture_output=True)
        opts = f"-p {self.port} -c listen_addresses=127.0.0.1 -k {self.dir} -c password_encryption=scram-sha-256 " + \
            " ".join(f"-c {k}={v}" for k, v in self.settings.items())
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-w", "-l", self.dir / "log", "-o", opts, "start"],
                       check=True, capture_output=True)
        return self

    def stop(self, keep: bool = False):
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-m", "fast", "stop"], capture_output=True)
        if not keep:
            shutil.rmtree(self.dir, ignore_errors=True)


def new_database(cluster, name: str, *, target=None) -> C.TwinDB:
    """Provision and migrate a twin database exactly as production does (ops/db provision, twin/migrate apply)."""
    C.provision(cluster, name)
    db = C.TwinDB(cluster, name, P.TWIN)
    db.migrate(target)
    return db


def guard_out(path: Path) -> Path:
    """Evidence and work files go outside the repository — or into its ignored `.ci-work/` directory (M5.1b:
    `.ci-work/m5-1b/`), which Git never sees. Nothing is ever written among the tracked files."""
    path = Path(path).expanduser().resolve()
    ignored = REPO / ".ci-work"
    if (REPO == path or REPO in path.parents) and not (ignored == path or ignored in path.parents):
        raise SystemExit(f"{path} is inside the repository: evidence and work files are written outside it, or under "
                         f"{ignored} (ignored by Git)")
    path.mkdir(parents=True, exist_ok=True)
    return path


def free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def require_free(path: Path, need_bytes: int, what: str) -> int:
    """Refuse to start database work that could exhaust the disk (it has happened on this machine)."""
    free = free_bytes(path)
    if free < need_bytes:
        raise SystemExit(f"{what}: {free / 1e9:.1f} GB free at {path}, {need_bytes / 1e9:.1f} GB required — not started")
    return free


def environment(cluster=None) -> dict:
    cpu = "UNKNOWN"
    try:
        cpu = next(l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name"))
    except (OSError, StopIteration):
        pass
    mem_kb = None
    try:
        mem_kb = int(next(l.split()[1] for l in open("/proc/meminfo") if l.startswith("MemTotal")))
    except (OSError, StopIteration):
        pass
    import duckdb
    import psycopg2
    import pyarrow
    import sqlalchemy
    from PE.twin.identity import IMPORTER_NAME, IMPORTER_VERSION
    out = {
        "class": "DEV (05 §1.2: developer-machine results are never acceptance evidence for SRV-REF targets)",
        "cpu": cpu, "logical_cpus": os.cpu_count(), "ram_gb": None if mem_kb is None else round(mem_kb / 1048576, 2),
        "os": platform.platform(), "python": platform.python_version(), "load_average_1_5_15": list(os.getloadavg()),
        "load_note": "the host is shared: the load average includes work outside this process tree",
        "versions": {"duckdb": duckdb.__version__, "pyarrow": pyarrow.__version__, "psycopg2": psycopg2.__version__,
                     "sqlalchemy": sqlalchemy.__version__, IMPORTER_NAME: IMPORTER_VERSION},
        "git_head": subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(),
        "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if cluster is not None:
        with C.create_engine(cluster.url(), poolclass=C.NullPool).connect() as c:
            out["postgresql"] = c.execute(text("SHOW server_version")).scalar()
            out["postgresql_settings"] = {k: c.execute(text(f"SHOW {k}")).scalar() for k in sorted(
                {*BENCH_SETTINGS, "wal_level", "effective_cache_size", "random_page_cost", "max_parallel_workers_per_gather"})}
    return out


def postgis_versions(db) -> dict:
    with db.superuser().connect() as c:
        return {"postgis": c.execute(text("SELECT postgis_lib_version()")).scalar(),
                "geos": c.execute(text("SELECT postgis_geos_version()")).scalar(),
                "proj": c.execute(text("SELECT postgis_proj_version()")).scalar()}


def percentiles(samples_ms: list[float]) -> dict:
    """Nearest-rank percentiles (05 §1.3) of latencies in milliseconds."""
    s = sorted(samples_ms)
    n = len(s)
    if not n:
        return {"n": 0}

    def rank(p):
        return s[min(n - 1, max(0, math.ceil(p / 100 * n) - 1))]
    return {"n": n, "p50_ms": round(rank(50), 3), "p75_ms": round(rank(75), 3), "p95_ms": round(rank(95), 3),
            "p99_ms": round(rank(99), 3), "min_ms": round(s[0], 3), "max_ms": round(s[-1], 3),
            "mean_ms": round(sum(s) / n, 3)}


def write_json(path: Path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, default=str, ensure_ascii=False) + "\n")
    print(f"wrote {path}", file=sys.stderr)


def relation_sizes(db, like: tuple = ("m4_%", "source_%", "identity_%", "asset%", "wsp_%")) -> dict:
    with db.superuser().connect() as c:
        rows = c.execute(text("""
            SELECT c.relname, pg_relation_size(c.oid), pg_total_relation_size(c.oid), c.reltuples::bigint
              FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname LIKE ANY (:l) ORDER BY 3 DESC"""), {"l": list(like)})
        tables = [{"table": r[0], "heap_bytes": r[1], "total_bytes": r[2], "reltuples": r[3]} for r in rows]
        return {"database_bytes": c.execute(text("SELECT pg_database_size(current_database())")).scalar(), "tables": tables}
