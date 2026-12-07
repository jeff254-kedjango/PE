"""Performance evidence for the database remediation (docs/production-readiness/
DATABASE_REMEDIATION_REPORT.md §Performance). Disposable PostgreSQL only: a throwaway cluster is
initdb'd into a private temp dir (loopback / its own socket), used, and removed.

    PYTHONPATH=<root containing PE> python dev/bench/db_readiness_bench.py \\
        --old-root <root of the baseline tree> --new-root <root of this tree> --out results.json

  runtime   the SAME workload through each tree's own request engine (weespas/core/database.py
            make_request_engine), as the restricted runtime role weespas_app, against the same
            database: 30 warm-up + 200 measured operations each of
              pk      SELECT a property by primary key
              page    the first page of active listings joined to their address (ORDER BY created_at)
            plus connection ESTABLISHMENT (a new libpq connection through the engine's own creator)
            and pool CHECKOUT wait (warm QueuePool). --rounds (default 4) rounds in ABBA order, each
            with its own warm-up; P50 / P95 are computed over the POOLED samples (800 per tree per
            workload), and each tree's effective engine configuration is recorded and compared.
  verify    start-up verification (core/schema_check.verify_database) old vs new, 30 + 200.
  migrate   adopt-legacy on a fresh copy of the 657-row synthetic legacy fixture, 5 repetitions:
            elapsed (median / max); a failed run aborts the bench. Lock waits are NOT instrumented.
  backup    pg_backup as the backup role, 5 repetitions: elapsed, dump / encrypt / verify seconds,
            encrypted size, throughput; then pg_restore_drill into a second throwaway cluster, 5
            repetitions: total (the measured drill RTO) and per-phase seconds (a private redis-server
            on a unix socket serves the restored application's readiness check).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import statistics
import subprocess  # nosec B404  # runs initdb / pg_ctl of --pg-bin, redis-server and this interpreter with argv lists, never a shell
import sys
import tempfile
import textwrap
import time
import uuid
from pathlib import Path

_WORKER = r'''
import json, os, statistics, sys, time
os.environ.setdefault("SECRET_KEY", "x" * 48)
from sqlalchemy import text
from PE.weespas.core import database
kind, warm, n = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
url = os.environ["DATABASE_URL"]
def pct(xs, p):
    xs = sorted(xs); k = max(0, min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1)))))
    return xs[k]
def run(fn):
    for _ in range(warm): fn()
    out = []
    for _ in range(n):
        t = time.perf_counter(); fn(); out.append((time.perf_counter() - t) * 1000)
    return {"p50_ms": round(statistics.median(out), 4), "p95_ms": round(pct(out, 95), 4),
            "mean_ms": round(statistics.fmean(out), 4), "n": n, "warmup": warm, "samples": out}
res = {}
if kind == "runtime":
    # The effective engine configuration of THIS tree's request engine (recorded, not assumed).
    seen = {}
    real = database.create_engine
    def spy(u, **kw):
        seen.update({k: (v if k != "connect_args" else dict(sorted(v.items()))) for k, v in kw.items()})
        return real(u, **kw)
    database.create_engine = spy
    eng = database.make_request_engine(url)
    database.create_engine = real
    res["engine_config"] = {k: v for k, v in sorted(seen.items())}
    ids = [r[0] for r in eng.connect().execute(text("SELECT id FROM properties ORDER BY id"))]
    i = [0]
    def pk():
        i[0] = (i[0] + 1) % len(ids)
        with eng.connect() as c:
            c.execute(text("SELECT id, title, price, category_id FROM properties WHERE id = :i"), {"i": ids[i[0]]}).all()
    def page():
        with eng.connect() as c:
            c.execute(text("SELECT p.id, p.title, p.price, a.city FROM properties p JOIN addresses a "
                           "ON a.property_id = p.id WHERE p.is_active ORDER BY p.created_at DESC LIMIT 20")).all()
    def checkout():
        c = eng.connect(); c.close()
    res["pk"] = run(pk); res["page"] = run(page); res["pool_checkout"] = run(checkout)
    # Establishment: a NEW libpq connection with exactly this tree's connect arguments (the pool's
    # own creator), bypassing the pool.
    def connect():
        raw = eng.pool._creator(); raw.close()
    res["connect"] = run(connect)
    eng.dispose()
elif kind == "verify":
    from PE.weespas.core.schema_check import verify_database
    eng = database.make_request_engine(url)
    res["verify"] = run(lambda: verify_database(eng))
    eng.dispose()
print("RESULT " + json.dumps(res))
'''


def _pct(xs, p):
    xs = sorted(xs)
    return xs[max(0, min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1)))))]


class Cluster:
    def __init__(self, pg_bin: Path):
        self.bin = pg_bin
        self.dir = Path(tempfile.mkdtemp(prefix="pebench"))
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()

    def start(self):
        subprocess.run([self.bin / "initdb", "-D", self.dir / "data", "-U", "pgbench_su", "--auth=trust", "-E", "UTF8",  # nosec B603  # initdb of the operator's --pg-bin directory (or the /usr/lib/postgresql glob in main), argv list; -D is this object's mkdtemp directory
                        "--locale=C"], check=True, capture_output=True)
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-w", "-l", self.dir / "log", "-o",  # nosec B603  # pg_ctl of the same pg_bin, argv list; the -o string holds only the port from getsockname() and the mkdtemp directory
                        f"-p {self.port} -c listen_addresses=127.0.0.1 -k {self.dir} -c max_connections=100", "start"],
                       check=True, capture_output=True)
        return self

    def stop(self):
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-m", "fast", "stop"], capture_output=True)  # nosec B603  # pg_ctl of the same pg_bin, argv list; -D is this object's mkdtemp directory
        shutil.rmtree(self.dir, ignore_errors=True)

    def url(self, db="postgres", user="pgbench_su"):
        return f"postgresql+psycopg2://{user}@127.0.0.1:{self.port}/{db}"

    def admin(self, sql):
        from sqlalchemy import create_engine, text
        e = create_engine(self.url(), isolation_level="AUTOCOMMIT")
        with e.connect() as c:
            c.execute(text(sql))
        e.dispose()

    def settings(self) -> dict:
        from sqlalchemy import create_engine, text
        e = create_engine(self.url())
        with e.connect() as c:
            out = {n: c.execute(text(f"SHOW {n}")).scalar() for n in
                   ("server_version", "shared_buffers", "work_mem", "fsync", "synchronous_commit", "max_connections")}
        e.dispose()
        return out


def _env(root: str, **extra) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ALEMBIC_", "DATABASE_", "BACKUP_", "MIGRATION_"))}
    env.update({"PYTHONPATH": root, "SECRET_KEY": secrets.token_urlsafe(48), "APP_ENV": "test",
                "PYTHONDONTWRITEBYTECODE": "1", "LEGACY_STORE_FENCE_ON_STARTUP": "false", **extra})
    return env


def _worker(root: str, kind: str, url: str, warm: int, n: int) -> dict:
    r = subprocess.run([sys.executable, "-c", _WORKER, kind, str(warm), str(n)], env=_env(root, DATABASE_URL=url,  # nosec B603  # this interpreter runs the _WORKER literal above; kind is "runtime" / "verify" from main, warm / n are argparse ints
                       DATABASE_SCHEMA_STARTUP="verify"), capture_output=True, text=True, timeout=1800,
                       cwd=tempfile.gettempdir())
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("RESULT ")), None)
    if not line:
        raise RuntimeError(f"worker failed: {r.stdout[-1500:]} {r.stderr[-3000:]}")
    return json.loads(line[7:])


def _build_db(cl: Cluster, new_root: str) -> tuple[str, str, str]:
    """A provisioned database holding the synthetic legacy fixture, adopted to head (as production)."""
    name = "bench_" + uuid.uuid4().hex[:8]
    cl.admin(f"CREATE DATABASE {name}")
    code = textwrap.dedent(f"""
        from PE.weespas.tests.postgres import legacy_fixture as LF
        print(LF.build({cl.url(name)!r}))
        from sqlalchemy import create_engine
        from PE.ops.db import privileges as P
        e = create_engine({cl.url(name)!r})
        with e.begin() as c:
            P.provision(c, P.WEESPAS, log=lambda *_: None)
        e.dispose()
    """)
    r = subprocess.run([sys.executable, "-c", code], env=_env(new_root, DATABASE_URL=cl.url(name)), capture_output=True,  # nosec B603  # this interpreter runs the literal above; the only interpolation is repr() of cl.url(name) — loopback URL of the throwaway cluster, name = "bench_" + uuid hex
                       text=True, timeout=600)
    if r.returncode:
        raise RuntimeError(r.stderr[-3000:])
    return name, cl.url(name, "weespas_migrator"), cl.url(name, "weespas_app")


def _adopt(cl, new_root, name, mig_url) -> float:
    t = time.perf_counter()
    r = subprocess.run([sys.executable, "-m", "PE.weespas.scripts.db_migrate", "adopt-legacy", "--database", name],  # nosec B603  # this interpreter, fixed module; name is the "bench_" + uuid hex database made by _build_db
                       env=_env(new_root, APP_ENV="production", ALEMBIC_DATABASE_URL=mig_url,
                                ALEMBIC_SET_ROLE="weespas_owner", DATABASE_URL=mig_url),
                       capture_output=True, text=True, timeout=600, cwd=str(Path(new_root) / "PE" / "weespas"))
    if r.returncode:
        raise RuntimeError(r.stdout[-2000:] + r.stderr[-3000:])
    return time.perf_counter() - t


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--old-root", required=True)
    ap.add_argument("--new-root", required=True)
    ap.add_argument("--pg-bin", default="")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--warmup", type=int, default=30)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--rounds", type=int, default=4)
    a = ap.parse_args(argv)
    pg_bin = Path(a.pg_bin) if a.pg_bin else Path(sorted(Path("/usr/lib/postgresql").glob("*/bin/initdb"))[-1]).parent
    os.environ["PG_BIN"] = str(pg_bin)
    sys.path.insert(0, a.new_root)
    out: dict = {"host": {"python": sys.version.split()[0], "pg_bin": str(pg_bin)}}
    redis_server = shutil.which("redis-server")
    if not redis_server:
        raise SystemExit("redis-server not found on PATH (needed for the restore drill's readiness check)")
    cl = Cluster(pg_bin).start()
    target = Cluster(pg_bin).start()
    rdir = Path(tempfile.mkdtemp(prefix="pebr"))
    redis = subprocess.Popen([redis_server, "--port", "0", "--unixsocket", str(rdir / "r.sock"), "--save", "",  # nosec B603  # absolute path from shutil.which above, argv list; the socket / dir are this run's mkdtemp directory
                              "--appendonly", "no", "--dir", str(rdir)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    redis_url = f"unix://{rdir / 'r.sock'}?db=0"
    try:
        out["server"] = cl.settings()
        name, mig, app = _build_db(cl, a.new_root)
        out["dataset"] = {"tables": 9, "rows": 657, "shape": "synthetic legacy fixture, adopted to e8f9a0b1c2d3"}
        out["adopt_initial_s"] = round(_adopt(cl, a.new_root, name, mig), 3)
        # runtime: alternate old / new, 2 rounds each
        rounds = {"old": [], "new": []}
        order = [("old", a.old_root), ("new", a.new_root)]
        for r_i in range(a.rounds):
            for which, root in (order if r_i % 2 == 0 else order[::-1]):     # ABBA: cancels drift
                rounds[which].append(_worker(root, "runtime", app, a.warmup, a.n))
        pooled = {}
        for which in rounds:
            pooled[which] = {}
            for metric in ("pk", "page", "pool_checkout", "connect"):
                xs = [x for r in rounds[which] for x in r[metric]["samples"]]
                pooled[which][metric] = {"n": len(xs), "p50_ms": round(statistics.median(xs), 4),
                                         "p95_ms": round(_pct(xs, 95), 4)}
        for which in rounds:
            for r in rounds[which]:
                for metric in ("pk", "page", "pool_checkout", "connect"):
                    r[metric].pop("samples", None)
        out["runtime"] = {"rounds": rounds, "pooled": pooled,
                          "p95_change_pct": {m: round(100 * (pooled["new"][m]["p95_ms"] / pooled["old"][m]["p95_ms"] - 1), 2)
                                             for m in pooled["old"]},
                          "p50_change_pct": {m: round(100 * (pooled["new"][m]["p50_ms"] / pooled["old"][m]["p50_ms"] - 1), 2)
                                             for m in pooled["old"]},
                          "engine_config_identical": all(r["engine_config"] == rounds["old"][0]["engine_config"]
                                                         for w in rounds for r in rounds[w]),
                          "engine_config": rounds["new"][0]["engine_config"]}
        vr = {"old": [], "new": []}
        for which, root in (("old", a.old_root), ("new", a.new_root)):
            vr[which].append(_worker(root, "verify", app, a.warmup, a.n))
            vr[which][-1]["verify"].pop("samples", None)
        out["verify"] = vr
        # migration repetitions on fresh copies
        mig_runs = []
        for _ in range(a.reps):
            n2, m2, _app2 = _build_db(cl, a.new_root)
            mig_runs.append(_adopt(cl, a.new_root, n2, m2))
            cl.admin(f"DROP DATABASE {n2} WITH (FORCE)")
        out["migrate"] = {"runs_s": [round(x, 3) for x in mig_runs], "median_s": round(statistics.median(mig_runs), 3),
                          "max_s": round(max(mig_runs), 3),
                          # every run completed: any failure (a lock timeout included) aborts the bench.
                          # Lock WAITS are not instrumented here; bounded acquisition is proven by
                          # tests/postgres/test_legacy_adoption.py::test_lock_acquisition_is_bounded.
                          "runs_failed": 0, "lock_wait_instrumented": False}
        # backup + restore drill repetitions
        work = Path(tempfile.mkdtemp(prefix="pebk"))
        pf = work / "pass"
        pf.write_text(secrets.token_urlsafe(32))
        pf.chmod(0o600)
        bruns, druns = [], []
        for i in range(a.reps):
            dest = work / f"d{i}"
            t = time.perf_counter()
            r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas", "--dest", str(dest)],  # nosec B603  # this interpreter, fixed module; dest is under this run's mkdtemp directory
                               env=_env(a.new_root, PG_BIN=str(pg_bin), BACKUP_DATABASE_URL=cl.url(name, "weespas_backup"),
                                        BACKUP_PASSPHRASE_FILE=str(pf)), capture_output=True, text=True, timeout=600)
            el = time.perf_counter() - t
            st = json.loads((dest / "latest.json").read_text())
            if st["status"] != "ok":
                raise RuntimeError(json.dumps(st))
            m = json.loads((dest / st["manifest"]).read_text())
            bruns.append({"elapsed_s": round(el, 3), "dump_s": m["dump_seconds"], "encrypt_s": m["encrypt_seconds"],
                          "verify_s": m["verify_seconds"], "bytes_plain": m["bytes_plain"], "bytes_encrypted": m["bytes"],
                          "throughput_MBps": round(m["bytes_plain"] / 1e6 / max(m["dump_seconds"], 1e-6), 3)})
            code = textwrap.dedent(f"""
                import json
                from pathlib import Path
                from PE.ops.backup import pg_restore_drill
                rep = pg_restore_drill.drill(Path({str(dest / st['manifest'])!r}), "weespas", "drill_{i}",
                                             {target.url()!r}, {str(pf)!r}, app_env={{"PYTHONPATH": {a.new_root!r},
                                             "APP_ENV": "production", "SECRET_KEY": {secrets.token_urlsafe(48)!r},
                                             "REDIS_URL": {redis_url!r}, "LEGACY_STORE_FENCE_ON_STARTUP": "false",
                                             "COOKIE_SECURE": "false"}}, keep=False)
                print("DRILL " + json.dumps(rep))
            """)
            r = subprocess.run([sys.executable, "-c", code], env=_env(a.new_root, PG_BIN=str(pg_bin), DATABASE_URL=target.url()),  # nosec B603  # this interpreter runs the literal above; every interpolated value goes through repr() (mkdtemp paths, loopback URLs, --new-root, a fresh token) except the loop index i
                               capture_output=True, text=True, timeout=900)
            line = next((ln for ln in r.stdout.splitlines() if ln.startswith("DRILL ")), None)
            rep = json.loads(line[6:]) if line else {"ok": False, "error": r.stderr[-2000:]}
            druns.append({"ok": rep.get("ok"), "failed": rep.get("failed"), "rto_s": rep.get("rto_seconds"),
                          "phases_s": {k: v.get("seconds") for k, v in rep.get("phases", {}).items()},
                          "phase_errors": {k: v.get("error") for k, v in rep.get("phases", {}).items() if not v.get("ok")}})
            target.admin(f"DROP DATABASE IF EXISTS drill_{i} WITH (FORCE)")
        shutil.rmtree(work, ignore_errors=True)
        el = [b["elapsed_s"] for b in bruns]
        out["backup"] = {"runs": bruns, "median_s": round(statistics.median(el), 3), "max_s": round(max(el), 3)}
        rto = [d["rto_s"] for d in druns if d["ok"]]
        out["restore_drill"] = {"runs": druns, "passed": len(rto), "median_s": round(statistics.median(rto), 3) if rto else None,
                                "max_s": round(max(rto), 3) if rto else None}
    finally:
        cl.stop()
        target.stop()
        redis.terminate()
        shutil.rmtree(rdir, ignore_errors=True)
    a.out.write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
