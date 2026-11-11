"""Real PostgreSQL + real Redis for the session-authority suite.

  * one throwaway PostgreSQL 14+ cluster per test session (initdb into a private temp dir,
    TCP on a free localhost port, fsync off) — never the developer's database;
  * a fresh database per test, cloned from a template that holds the full ORM schema;
  * a private redis-server per test (its own unix socket and data dir) that tests may stop,
    restart empty, snapshot and restore.

No mocks of either: these tests exist to prove what PostgreSQL row locks / READ COMMITTED
snapshots / triggers / a hot standby, and Redis restarts and snapshot restores, actually do. Without `initdb` / `redis-server` they are
skipped — unless WEESPAS_REQUIRE_PG_TESTS=1 (set it in CI), which turns the skip into a failure.
"""
from __future__ import annotations

import glob
import os
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import pytest
import redis
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from PE.weespas.core.database import Base


def _require_or_skip(reason: str):
    if os.environ.get("WEESPAS_REQUIRE_PG_TESTS", "").strip().lower() in {"1", "true", "yes"}:
        pytest.fail(f"{reason} (WEESPAS_REQUIRE_PG_TESTS is set: a failure, not a skip)")
    pytest.skip(reason)


def _pg_bin():
    pg_ctl = shutil.which("pg_ctl")
    if not pg_ctl:
        found = sorted(glob.glob("/usr/lib/postgresql/*/bin/pg_ctl"))
        pg_ctl = found[-1] if found else None
    return Path(pg_ctl).parent if pg_ctl else None


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class PgCluster:
    def __init__(self):
        self.bin = _pg_bin()
        self.dir = Path(tempfile.mkdtemp(prefix="wpg"))   # short: the socket path limit is ~107
        self.port = _free_port()

    def start(self):
        subprocess.run([self.bin / "initdb", "-D", self.dir / "data", "-U", "pgtest", "--auth=trust",
                        "-E", "UTF8", "--locale=C"], check=True, capture_output=True)
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-w", "-l", self.dir / "log",
                        "-o", f"-p {self.port} -c listen_addresses=127.0.0.1 -k {self.dir} "
                              f"-c fsync=off -c max_connections=200", "start"],
                       check=True, capture_output=True)

    def start_existing(self):
        """Start the (stopped) cluster again on its data directory and port."""
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-w", "-l", self.dir / "log",
                        "-o", f"-p {self.port} -c listen_addresses=127.0.0.1 -k {self.dir} "
                              f"-c fsync=off -c max_connections=200", "start"],
                       check=True, capture_output=True)

    def stop(self):
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-m", "immediate", "stop"],
                       capture_output=True)
        if os.environ.get("WEESPAS_PG_KEEP_LOG"):
            shutil.copy(self.dir / "log", os.environ["WEESPAS_PG_KEEP_LOG"])
        shutil.rmtree(self.dir, ignore_errors=True)

    def url(self, db: str = "postgres") -> str:
        return f"postgresql+psycopg2://pgtest@127.0.0.1:{self.port}/{db}"

    def admin(self, sql: str) -> None:
        eng = create_engine(self.url(), isolation_level="AUTOCOMMIT")
        with eng.connect() as c:
            c.execute(text(sql))
        eng.dispose()


@pytest.fixture(scope="session", autouse=True)
def _shared_benchmark_lock():
    """This suite initdb's several throwaway clusters and writes dumps, encrypted archives and media
    trees: it is disk-heavy, so it runs only while holding the SHARED host-wide lock that also
    serializes the disaster-recovery benchmarks (ops/backup/benchmarks/bench_lock.py). Taken before
    any cluster starts (pg_cluster depends on it), non-blocking: if another run holds it the session
    stops at once with exit status 75 — no cluster, database or file of this session is created."""
    from PE.ops.backup.benchmarks import bench_lock
    try:
        lock = bench_lock.acquire_benchmark_lock("weespas/tests/postgres")
    except bench_lock.LockHeld as exc:
        pytest.exit(str(exc), returncode=bench_lock.EXIT_LOCK_HELD)
    except bench_lock.LockError as exc:
        pytest.exit(f"benchmark lock unavailable (fail closed): {exc}", returncode=bench_lock.EXIT_LOCK_UNAVAILABLE)
    yield lock
    lock.release()


@pytest.fixture(scope="session", autouse=True)
def _client_tools_match_the_test_clusters():
    """Every cluster of this suite is built from _pg_bin(); the backup / restore tools that talk to
    them in-process must be of that same major version. A PG_BIN inherited from the developer's shell
    (e.g. PostgreSQL 18 client tools beside a PostgreSQL 14 server) would make pg_restore send settings
    the server rejects — which the tools now REFUSE up front (pg_backup.check_restore_tools; proven in
    test_backup_hardening.py). The subprocess helpers already pin PG_BIN the same way."""
    bin_dir = _pg_bin()
    saved = os.environ.get("PG_BIN")
    if bin_dir is not None:
        os.environ["PG_BIN"] = str(bin_dir)
    yield
    if saved is None:
        os.environ.pop("PG_BIN", None)
    else:
        os.environ["PG_BIN"] = saved


@pytest.fixture(scope="session")
def pg_cluster(_shared_benchmark_lock):
    if _pg_bin() is None:
        _require_or_skip("PostgreSQL (initdb / pg_ctl) not installed")
    cluster = PgCluster()
    try:
        cluster.start()
    except subprocess.CalledProcessError as exc:
        _require_or_skip(f"could not start a throwaway PostgreSQL: {exc.stderr[-300:]!r}")
    import PE.weespas.main  # noqa: F401  (registers every model on Base.metadata)
    cluster.admin("CREATE DATABASE tmpl")
    eng = create_engine(cluster.url("tmpl"))
    Base.metadata.create_all(eng)
    eng.dispose()
    yield cluster
    cluster.stop()


@pytest.fixture
def pg(pg_cluster):
    """A fresh database with the full schema; yields (url, engine, sessionmaker)."""
    name = "t_" + uuid.uuid4().hex[:12]
    pg_cluster.admin(f"CREATE DATABASE {name} TEMPLATE tmpl")
    url = pg_cluster.url(name)
    engine = create_engine(url, pool_size=30, max_overflow=30)
    SM = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    yield url, engine, SM
    engine.dispose()
    pg_cluster.admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


class PrivateRedis:
    def __init__(self):
        if not shutil.which("redis-server"):
            _require_or_skip("redis-server not installed")
        self.dir = Path(tempfile.mkdtemp(prefix="wrd"))
        self.sock = self.dir / "r.sock"
        self.proc = None

    def start(self):
        self.proc = subprocess.Popen(
            ["redis-server", "--port", "0", "--unixsocket", str(self.sock), "--dir", str(self.dir),
             "--dbfilename", "dump.rdb", "--save", "", "--appendonly", "no"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(200):
            try:
                if self.client().ping():
                    return self
            except redis.RedisError:
                time.sleep(0.025)
        raise RuntimeError("private redis-server did not start")

    def client(self, **kw):
        # No client-side retries: a stopped store must fail fast.
        from redis.backoff import NoBackoff
        from redis.retry import Retry
        return redis.Redis(unix_socket_path=str(self.sock), decode_responses=True,
                           socket_connect_timeout=1, socket_timeout=1, retry=Retry(NoBackoff(), 0), **kw)

    def url(self) -> str:
        return f"unix://{self.sock}?db=0"

    def snapshot(self, name: str) -> None:
        self.client().save()
        shutil.copy(self.dir / "dump.rdb", self.dir / name)

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            self.proc = None

    def restart(self, from_snapshot: str | None = None):
        """Stop, then start EMPTY — or loaded from a saved snapshot (a stale restore)."""
        self.stop()
        (self.dir / "dump.rdb").unlink(missing_ok=True)
        if from_snapshot:
            shutil.copy(self.dir / from_snapshot, self.dir / "dump.rdb")
        return self.start()

    def close(self):
        self.stop()
        shutil.rmtree(self.dir, ignore_errors=True)


@pytest.fixture
def store():
    """A private, real Redis (pre-M3 commerce / InSAR's enforcement store, for the tests that
    prove it no longer has any say — snapshots, restores, the legacy fence)."""
    r = PrivateRedis().start()
    yield r
    r.close()


def pre_m3_downstream_decision(client, sub: str, sid: str, ae: int = 0) -> str:
    """Exactly the decision a PRE-M3 commerce / InSAR takes (their old auth_epoch.is_current) on
    the store: "accept", "refuse" (401) or "unavailable" (503). Used to show what an un-upgraded
    instance would do — never what the current services do (they ask the session authority)."""
    try:
        cp, epoch, state = client.mget("pe:auth_store:checkpoint", f"pe:auth_epoch:{sub}",
                                       f"pe:auth_session:{sid}")
    except redis.RedisError:
        return "unavailable"
    if cp != "ok":
        return "unavailable"
    try:
        current = int(epoch) if epoch is not None else 0
    except ValueError:
        return "unavailable"
    if ae < current:
        return "refuse"
    return "accept" if state == "active" else "refuse"
