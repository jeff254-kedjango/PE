"""M5 evidence import: the working tree (candidate) against a baseline commit — a comparison that proves WHAT it ran.

    PY=.ci-work/venvs/twin/bin/python
    $PY dev/m5/compare_import.py --run-dir SAMPLE_DIR --baseline-rev <40-hex commit> --out .ci-work/m5-1c/benchmark [--workers N]

It needs no PYTHONPATH and imports nothing of the package: the code under measurement is never the code that measures.

  sources     both variants are MATERIALISED as real files under WORK/src (dev/m5/source_identity.py): the baseline
              from Git's object store at the exact commit, the candidate as a copy of the working tree (tracked files
              with their modifications + untracked files Git does not ignore). Deterministic SHA-256 digests; the two
              roots must be distinct directories with different content. No symlink into any checkout
  processes   every unit (dev/m5/_bench_unit.py) and every importer child (dev/m5/_child_bootstrap.py) is started
              from a neutral directory that contains no package PE, with PYTHONPATH = ONE variant root and nothing
              inherited; each reports the files its PE modules were loaded from, and every report is checked: all
              under its variant root, none under the other root or the checkout. A unit that fails the check is
              invalid — the comparison stops, FAIL, and reports nothing as measured
  workload    one run directory for both variants (its manifest SHA-256 is recorded and compared), the importer's
              defaults (500 000-row batches, 50 000-row COPY chunks, DuckDB 1 GB / 2 threads), one disposable cluster
              with durable settings, one fresh database per importer, provisioned and migrated by the variant itself
  design      one unmeasured warm-up per variant; then rounds of one unit per variant, the order alternating
              (round 1: baseline, candidate; round 2: candidate, baseline; round 3: baseline, candidate)
  workers     --workers N: N importer processes at the same time, each into its own database of the one cluster
              (independent concurrent imports — the importer has no workers inside one import). N = 1 is the plain
              import comparison
  variability relative range (max − min) / median of throughput and of wall time, per variant; above 0.15 (fixed:
              the M5.1c contract §5.6, not an option) ONE further batch of three alternating rounds is run and every
              valid run is used. If it is still above, the comparison is NOT VERIFIED — runs are never dropped
  budgets     candidate median throughput ≥ 90 % of the baseline's, median peak RSS ≤ 110 %, median P95 batch-commit
              interval ≤ 110 % (M5.1c acceptance targets); WAL and temporary bytes per stored row are reported and an
              increase above 10 % is flagged for explanation
  integrity   both snapshots are re-hashed before every unit and at the end (verify_snapshot); every process's module
              CONTENT digests must equal the snapshot's. A unit record from an earlier invocation is never reused
              (M5.1c closure: one comparison is one invocation, one cluster)
  cleanup     SIGTERM, SIGHUP and SIGINT stop the running unit's process group, stop the cluster and remove its
              directory and the snapshots, and write interrupted-wN.json (NOT VERIFIED). A SIGKILL cannot be handled:
              the next invocation sweeps a cluster directory whose recorded postmaster is gone, and refuses to start
              while one is still running (the W1 run of M5.1c was killed with its session and left 2.97 GB behind)

Exit status: 0 PASS, 1 FAIL, 3 NOT VERIFIED.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import platform
import shutil
import signal
import socket
import statistics
import subprocess  # nosec B404  # runs only initdb / pg_ctl of pg_bin() and this interpreter on the neutral copy of _bench_unit.py; list argv, no shell
import sys
import tempfile
import time
from pathlib import Path

import psycopg2

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
import host_lock as HL  # noqa: E402  (no package import: flock on two fixed paths)
import source_identity as SI  # noqa: E402  (no package import: it hashes and copies files)

# The durable settings of the M5 benchmark clusters — the same values as dev/m5/common.py BENCH_SETTINGS (that
# module imports the package under measurement, so it is not imported here; test_identity_hardening compares the two).
BENCH_SETTINGS = {"fsync": "on", "synchronous_commit": "on", "full_page_writes": "on", "shared_buffers": "2GB",
                  "work_mem": "32MB", "maintenance_work_mem": "256MB", "max_wal_size": "4GB", "checkpoint_timeout": "5min",
                  "max_connections": "100", "autovacuum": "on"}
SUPERUSER = "pgbench"
BUDGETS = {"median_rows_per_second_min_ratio": 0.90, "median_peak_rss_max_ratio": 1.10,
           "median_p95_batch_commit_interval_max_ratio": 1.10, "wal_or_temp_bytes_per_row_explain_above_ratio": 1.10}
ORDER = (("baseline", "candidate"), ("candidate", "baseline"), ("baseline", "candidate"))
MAX_RELATIVE_RANGE = 0.15                 # the M5.1c contract (§5.6): fixed, deliberately not a command-line option
UNIT_TIMEOUT_S = 4 * 3600                 # one unit (provisioning + N imports + verification) — far above a measured unit


class Interrupted(BaseException):
    """A signal asked the comparison to stop."""

    def __init__(self, signame: str):
        super().__init__(signame)
        self.signame = signame


def remove_inside(path: Path, root: Path) -> bool:
    """Remove `path` only if it lies strictly inside `root` (never root itself, never anything else)."""
    path, root = Path(path).resolve(), Path(root).resolve()
    if path == root or root not in path.parents:
        raise ValueError(f"refusing to remove {path}: it is outside {root}")
    if path.exists():
        shutil.rmtree(path)
        return True
    return False


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def sweep_stale_clusters(pg_root: Path) -> list[dict]:
    """Cluster directories of THIS comparison's work directory left by an invocation that was killed. A directory whose
    data/postmaster.pid names a running process that refers to that directory is a live cluster: refuse to start.
    Any other directory (no pid file, or a pid that is gone or is another program) is removed and recorded."""
    pg_root = Path(pg_root)
    swept = []
    if not pg_root.is_dir():
        return swept
    for d in sorted(p for p in pg_root.iterdir() if p.is_dir()):
        pidfile = d / "data" / "postmaster.pid"
        pid = None
        if pidfile.is_file():
            try:
                pid = int(pidfile.read_text().split()[0])
            except (ValueError, IndexError):
                pid = None
        if pid is not None and _alive(pid):
            try:
                cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            except OSError:
                cmdline = ""
            if str(d / "data") in cmdline or str(d) in cmdline:
                raise SystemExit(f"cluster {d} is still running (postmaster pid {pid}): another comparison is using this work "
                                 "directory — not started")
        size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file() and not f.is_symlink())
        log_tail = (d / "log").read_text(errors="replace")[-600:] if (d / "log").is_file() else None
        remove_inside(d, pg_root)
        swept.append({"dir": str(d), "postmaster_pid": pid, "bytes": size, "log_tail": log_tail,
                      "reason": "left by an earlier invocation that did not stop it (killed); its postmaster is not running"})
    return swept
EXTENSION = (("candidate", "baseline"), ("baseline", "candidate"), ("candidate", "baseline"))


def pg_bin() -> Path:
    env = os.environ.get("PE_PG_BIN")
    if env and Path(env, "initdb").exists():
        return Path(env)
    for d in sorted(glob.glob("/usr/lib/postgresql/*/bin"), reverse=True):
        major = Path(d).parent.name
        if Path(d, "initdb").exists() and Path(f"/usr/share/postgresql/{major}/extension/postgis.control").exists():
            return Path(d)
    raise SystemExit("no PostgreSQL server binaries with PostGIS (set PE_PG_BIN)")


class Cluster:
    def __init__(self, root: Path):
        self.bin = pg_bin()
        root.mkdir(parents=True, exist_ok=True)
        self.dir = Path(tempfile.mkdtemp(prefix="pg", dir=root))
        # the Unix socket lives in a SHORT directory of its own: a socket path is limited to ~107 bytes, and a work
        # directory deep in a checkout or a test's temporary directory exceeds it (the cluster then fails to start)
        self.socket_dir = Path(tempfile.mkdtemp(prefix="pgs"))
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()

    def start(self):
        subprocess.run([self.bin / "initdb", "-D", self.dir / "data", "-U", SUPERUSER, "--auth=trust", "-E", "UTF8", "--locale=C"],  # nosec B603  # list argv, no shell; initdb by absolute path under pg_bin(); the data directory is the mkdtemp directory of __init__, the rest is literal
                       check=True, capture_output=True)
        opts = f"-p {self.port} -c listen_addresses=127.0.0.1 -k {self.socket_dir} -c password_encryption=scram-sha-256 " + \
            " ".join(f"-c {k}={v}" for k, v in BENCH_SETTINGS.items())
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-w", "-l", self.dir / "log", "-o", opts, "start"],  # nosec B603  # list argv, no shell; pg_ctl by absolute path under pg_bin(); opts = the port and mkdtemp socket directory of __init__ plus the literal BENCH_SETTINGS
                       check=True, capture_output=True)
        return self

    def stop(self):
        if (self.dir / "data" / "postmaster.pid").exists():
            r = subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-m", "fast", "-w", "-t", "60", "stop"], capture_output=True)  # nosec B603  # list argv, no shell; pg_ctl by absolute path under pg_bin(); only this cluster's own data directory and literal options
            if r.returncode != 0:
                subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-m", "immediate", "-w", "stop"], capture_output=True)  # nosec B603  # list argv, no shell; pg_ctl by absolute path under pg_bin(); only this cluster's own data directory and literal options
        shutil.rmtree(self.dir, ignore_errors=True)
        shutil.rmtree(self.socket_dir, ignore_errors=True)

    def query(self, sql: str):
        con = psycopg2.connect(host="127.0.0.1", port=self.port, dbname="postgres", user=SUPERUSER)
        try:
            with con.cursor() as cur:
                cur.execute(sql)
                return cur.fetchall()
        finally:
            con.close()


def environment(cluster: Cluster | None) -> dict:
    cpu = "UNKNOWN"
    try:
        cpu = next(line.split(":", 1)[1].strip() for line in open("/proc/cpuinfo") if line.startswith("model name"))
    except (OSError, StopIteration):
        pass
    mem = {}
    for line in open("/proc/meminfo"):
        k, v = line.split(":", 1)
        if k in ("MemTotal", "MemAvailable", "SwapTotal"):
            mem[k] = int(v.split()[0]) * 1024
    out = {"class": "DEV (05 §1.2): a developer machine — measurements, never acceptance evidence for SRV-REF targets",
           "cpu": cpu, "logical_cpus": os.cpu_count(), "memory_bytes": mem, "os": platform.platform(),
           "python": platform.python_version(), "python_executable": sys.executable,
           "load_average_1_5_15": list(os.getloadavg()), "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "psycopg2": psycopg2.__version__}
    for mod in ("duckdb", "pyarrow", "sqlalchemy"):
        try:
            out[mod] = __import__(mod).__version__
        except ImportError:
            out[mod] = None
    if cluster is not None:
        out["postgresql"] = cluster.query("SHOW server_version")[0][0]
        out["postgresql_settings"] = {k: cluster.query(f"SHOW {k}")[0][0] for k in sorted(
            {*BENCH_SETTINGS, "wal_level", "effective_cache_size", "random_page_cost", "max_parallel_workers_per_gather"})}
        out["cluster_dir"], out["cluster_system_identifier"] = str(cluster.dir), cluster.query(
            "SELECT system_identifier::text FROM pg_control_system()")[0][0]
    return out


def spread(values: list[float]) -> dict:
    med = statistics.median(values)
    return {"n": len(values), "median": med, "min": min(values), "max": max(values),
            "relative_range": (max(values) - min(values)) / med if med else None, "values": values}


def summarise(units: list[dict]) -> dict:
    def col(key):
        return [u[key] for u in units]
    return {"measured_runs": len(units), "labels": col("label"),
            "wall_seconds": spread(col("wall_seconds")), "rows_per_second": spread(col("rows_per_second")),
            "peak_rss_mb": spread(col("peak_rss_mb_max_of_workers")),
            "peak_rss_mb_sum_of_workers": spread(col("peak_rss_mb_sum_of_workers")),
            "batch_commit_interval_p50_s": spread(col("batch_commit_interval_p50_s")),
            "batch_commit_interval_p95_s": spread(col("batch_commit_interval_p95_s")),
            "batches": spread(col("batches")), "rows_stored": spread(col("rows_stored")),
            "wal_bytes": spread(col("wal_bytes")), "wal_bytes_per_stored_row": spread(col("wal_bytes_per_stored_row")),
            "temp_files": spread(col("temp_files")), "temp_bytes": spread(col("temp_bytes")),
            "temp_bytes_per_stored_row": spread(col("temp_bytes_per_stored_row")),
            "transactions_committed": spread(col("transactions_committed")),
            "transactions_rolled_back": spread(col("transactions_rolled_back")),
            "final_database_bytes_per_database": spread([b for u in units for b in u["final_database_bytes"]]),
            "importer_phase_seconds_median": {k: statistics.median([c["importer_phase_seconds"][k] for u in units for c in u["children"]])
                                              for k in units[0]["children"][0]["importer_phase_seconds"]},
            "load_1min_max_during": col_system(units, "load_1min_max_during"),
            "cpu_busy_fraction_during": col_system(units, "cpu_busy_fraction_during"),
            "swap_used_during_bytes": col_system(units, "swap_used_during_bytes"),
            "rows_lost": sum(col("rows_lost")), "duplicates": sum(col("duplicates")),
            "failed_or_incomplete_imports": sum(col("failed_or_incomplete_imports")),
            "reconciliation_failures": sum(col("reconciliation_failures"))}


def col_system(units: list[dict], key: str) -> list:
    return [u["system"][key] for u in units]


def ratio(c: float, b: float):
    return None if not b else c / b


def stop_everything(state: dict, work: Path, src: Path, neutral: Path, keep_snapshots: bool) -> dict:
    """Stop the running unit (its whole process group), stop and remove the cluster, remove the snapshots and the
    neutral directory — each step on its own, so that one failing step does not leave the others undone."""
    done = {"unit_stopped": None, "cluster_removed": False, "snapshots_removed": False, "errors": []}
    proc = state.get("unit")
    if proc is not None and proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            done["unit_stopped"] = state.get("label")
        except (ProcessLookupError, PermissionError) as exc:
            done["errors"].append(f"unit: {exc}")
    cluster = state.get("cluster")
    if cluster is not None:
        try:
            cluster.stop()
            done["cluster_removed"] = not cluster.dir.exists()
            state["cluster"] = None
        except Exception as exc:                        # noqa: BLE001 — reported, the other steps still run
            done["errors"].append(f"cluster: {exc}")
    if not keep_snapshots:
        try:
            if src.exists():
                remove_inside(src, work)
            if neutral.exists():
                remove_inside(neutral, work)
            done["snapshots_removed"] = True
        except Exception as exc:                        # noqa: BLE001
            done["errors"].append(f"snapshots: {exc}")
    return done


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--baseline-rev", required=True, help="the full 40-character commit id of the baseline")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--work", type=Path, default=None, help="snapshots, the neutral directory and the cluster (default: OUT/work)")
    ap.add_argument("--workers", type=int, default=1, help="importer processes at the same time, each into its own database")
    ap.add_argument("--keep-snapshots", action="store_true", help="leave the two source snapshots (their manifests are kept anyway)")
    ap.add_argument("--min-free-gb", type=float, default=None)
    ap.add_argument("--import-arg", action="append", default=[],
                    help="an argument passed to every importer of BOTH variants (e.g. --evidence-class=artificial_test_fixture for a "
                         "smoke test on an artificial run); the acceptance comparison uses none: the importer's defaults")
    a = ap.parse_args()
    # A measured comparison (no --import-arg: the acceptance workload) holds the host lock for its whole duration: no
    # other measured run, in this or another session, and no disk-heavy suite of this session runs beside it
    # (host_lock.py). A smoke run on an artificial fixture (--import-arg …) is not a measurement and takes none.
    held = None if a.import_arg else HL.acquire(f"M5 importer comparison, {a.workers} importer(s) (compare_import.py)")
    out = a.out.expanduser().resolve()
    ignored = REPO / ".ci-work"
    if (REPO == out or REPO in out.parents) and not (ignored == out or ignored in out.parents):
        raise SystemExit(f"{out} is among the tracked files: evidence goes outside the repository or under {ignored}")
    work = (a.work or out / "work").expanduser().resolve()
    runs_dir = out / f"runs-w{a.workers}"
    runs_dir.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    need = (a.min_free_gb if a.min_free_gb is not None else 6 + 4 * a.workers) * 1024 ** 3
    free = shutil.disk_usage(work).free
    if free < need:
        raise SystemExit(f"{free / 1e9:.1f} GB free at {work}, {need / 1e9:.1f} GB required — not started")
    run_dir = a.run_dir.expanduser().resolve()
    manifest_sha = SI.sha256_file(run_dir / "run-manifest.json")
    manifest = json.loads((run_dir / "run-manifest.json").read_text())

    # ---- sources: materialise, digest, prove distinct ----
    src = work / "src"
    baseline = SI.materialise_baseline(REPO, a.baseline_rev, src / f"baseline-{a.baseline_rev[:12]}")
    staging = src / "candidate-staging"
    cand = SI.materialise_candidate(REPO, staging)
    final = src / f"candidate-{cand['digest']['sha256'][:12]}"
    if final.exists():
        shutil.rmtree(final)
    staging.rename(final)
    cand["root"], cand["package_dir"] = str(final), str(final / SI.PACKAGE)
    recheck = SI.tree_digest(final / SI.PACKAGE)
    if recheck["sha256"] != cand["digest"]["sha256"]:
        raise SI.SourceIdentityError("the candidate snapshot changed after it was written")
    distinct = SI.require_distinct(baseline, cand, REPO)
    roots = {"baseline": Path(baseline["root"]), "candidate": Path(cand["root"])}
    neutral = work / "neutral"
    if neutral.exists():
        shutil.rmtree(neutral)
    neutral.mkdir()
    for name in ("_bench_unit.py", "_child_bootstrap.py"):
        shutil.copyfile(HERE / name, neutral / name)
    if (neutral / SI.PACKAGE).exists() or (neutral.parent / SI.PACKAGE).exists():
        raise SI.SourceIdentityError(f"{neutral} or its parent contains a directory {SI.PACKAGE}: it is not neutral")
    identity = {
        "what": "source identity of the M5 import comparison",
        "checkout": str(REPO), "checkout_head": cand["starting_commit"],
        "baseline": {k: v for k, v in baseline.items() if k != "per_file"},
        "candidate": {k: v for k, v in cand.items() if k != "per_file"},
        "distinct": {k: v for k, v in distinct.items() if k != "difference"},
        "files_that_differ_between_baseline_and_candidate": distinct["difference"],
        "neutral_directory": {"path": str(neutral), "files": sorted(p.name for p in neutral.iterdir()),
                              "sha256": {p.name: SI.sha256_file(p) for p in sorted(neutral.iterdir())},
                              "note": "units and importer children start here: sys.path[0] is this directory, which holds no package"},
        "harness_files_sha256": {n: SI.sha256_file(HERE / n) for n in ("compare_import.py", "source_identity.py", "_bench_unit.py",
                                                                    "_child_bootstrap.py")},
    }
    SI.write_identity(out / "source-identity.json", identity)
    for name, doc in (("baseline", baseline), ("candidate", cand)):
        (out / f"source-files-{name}.sha256").write_text("".join(f"{h}  {f}\n" for f, h in sorted(doc["per_file"].items())))
    print(f"baseline  {baseline['commit']}  digest {baseline['digest']['sha256'][:16]}…  {baseline['root']}", flush=True)
    print(f"candidate {cand['starting_commit']} + {len(cand['modified_or_added_files'])} changed files  digest "
          f"{cand['digest']['sha256'][:16]}…  {cand['root']}", flush=True)

    swept = sweep_stale_clusters(work / "pg")
    for sw in swept:
        print(f"swept stale cluster {sw['dir']} ({sw['bytes'] / 1e9:.2f} GB; postmaster {sw['postmaster_pid']} not running)", flush=True)
    snapshots = {"baseline": baseline, "candidate": cand}
    state = {"cluster": None, "unit": None, "label": None}

    def on_signal(signum, _frame):
        raise Interrupted(signal.Signals(signum).name)
    previous = {sig: signal.signal(sig, on_signal) for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
    units: dict = {"baseline": [], "candidate": []}
    warmups: dict = {}
    origin_checks: list = []
    snapshot_checks: list = []
    try:
        cluster = state["cluster"] = Cluster(work / "pg").start()
        env_doc = environment(cluster)
        env_doc["host_lock"] = ({k: v for k, v in held.record.items() if k != "token"} if held else
                                "not taken: a smoke run with --import-arg is not a measurement")

        def unit(variant: str, label: str) -> dict:
            target = runs_dir / f"{label}.json"
            other = [r for v, r in roots.items() if v != variant]
            if target.is_file():                    # a record of an earlier invocation: kept, renamed, never reused
                target.rename(target.with_suffix(f".earlier-invocation-{int(time.time())}.json"))
            for v in snapshots:
                snapshot_checks.append(dict(SI.verify_snapshot(snapshots[v]), before_unit=label, variant=v))
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "DATABASE_URL", "TWIN_DATABASE_URL",
                                                                    "TWIN_MIGRATION_DATABASE_URL")}
            env.update(PYTHONPATH=str(roots[variant]), PYTHONDONTWRITEBYTECODE="1")
            cmd = [sys.executable, str(neutral / "_bench_unit.py"), "--cluster-dir", str(cluster.dir), "--port", str(cluster.port),
                   "--run-dir", str(run_dir), "--out", str(target), "--label", label, "--variant", variant,
                   "--variant-root", str(roots[variant]), "--bootstrap", str(neutral / "_child_bootstrap.py"),
                   "--workers", str(a.workers), "--", *a.import_arg]
            with open(runs_dir / f"{label}.unit.log", "w") as log:
                # its own process group, so that an interruption stops the unit AND its importer children
                proc = state["unit"] = subprocess.Popen(cmd, env=env, cwd=str(neutral), stdout=log, stderr=subprocess.STDOUT,  # nosec B603  # cmd (built just above) is a list, no shell: sys.executable, the neutral copy of _bench_unit.py, this cluster's directory and port, resolved paths, the operator's --import-arg values after "--"
                                                        start_new_session=True)
                state["label"] = label
                try:
                    rc = proc.wait(timeout=UNIT_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    raise SystemExit(f"{label}: the unit did not finish within {UNIT_TIMEOUT_S} s and was stopped — the comparison FAILS")
                finally:
                    state["unit"] = None
            if not target.is_file():
                raise SystemExit(f"{label}: the unit left no record (exit {rc}); see {runs_dir / (label + '.unit.log')}")
            doc = json.loads(target.read_text())
            # the proof: every module of the package, in the unit and in every importer child, came from this variant
            if "children" not in doc:               # the unit stopped before any import (e.g. a database did not start empty)
                raise SystemExit(f"{label}: {doc.get('error', 'the unit stopped')} (exit {rc}) — the comparison FAILS; record {target}")
            forbidden = other + [REPO / "twin", REPO / "ops"]
            checks = [SI.check_origins(doc["unit_origins"], roots[variant], forbidden, f"{label} unit", snapshot=snapshots[variant])]
            for c in doc["children"]:
                if c.get("origins") is None:
                    raise SI.SourceIdentityError(f"{label} worker {c['worker']}: the importer reported no import origins")
                checks.append(SI.check_origins(c["origins"], roots[variant], forbidden, f"{label} importer worker {c['worker']}",
                                               snapshot=snapshots[variant]))
            doc["source_digest"] = (baseline if variant == "baseline" else cand)["digest"]["sha256"]
            doc["source_origin_checks"] = checks
            target.write_text(json.dumps(doc, indent=1, default=str) + "\n")
            origin_checks.extend(checks)
            if rc != 0 or not doc["valid"]:
                raise SystemExit(f"{label}: the import did not complete and reconcile (exit {rc}) — the comparison FAILS; "
                                 f"record {target}")
            if doc["manifest_sha256"] != manifest_sha:
                raise SystemExit(f"{label}: the unit imported manifest {doc['manifest_sha256']}, expected {manifest_sha}")
            print(f"{label}: {doc['wall_seconds']:.1f} s, {doc['rows_per_second']:,.0f} rows/s, peak RSS {doc['peak_rss_mb_max_of_workers']:.0f} MB, "
                  f"P95 batch interval {doc['batch_commit_interval_p95_s']} s, WAL {doc['wal_bytes'] / 1e9:.2f} GB, temp "
                  f"{doc['temp_bytes'] / 1e6:.1f} MB, load {doc['system']['load_average_before'][0]:.1f} → "
                  f"{doc['system']['load_average_after'][0]:.1f}", flush=True)
            return doc

        for variant in ("baseline", "candidate"):
            warmups[variant] = unit(variant, f"w{a.workers}-warmup-{variant}")
        rounds = list(ORDER)
        for n, order in enumerate(rounds, 1):
            for variant in order:
                units[variant].append(unit(variant, f"w{a.workers}-round{n}-{variant}"))

        def too_variable() -> dict:
            out_ = {}
            for variant in units:
                s = summarise(units[variant])
                for key in ("rows_per_second", "wall_seconds"):
                    if s[key]["relative_range"] > MAX_RELATIVE_RANGE:
                        out_[f"{variant}.{key}"] = round(s[key]["relative_range"], 4)
            return out_
        first_batch_variability = too_variable()
        extended = False
        if first_batch_variability:
            print(f"relative range above {MAX_RELATIVE_RANGE}: {first_batch_variability} — one further batch of three rounds", flush=True)
            extended = True
            for n, order in enumerate(EXTENSION, len(rounds) + 1):
                for variant in order:
                    units[variant].append(unit(variant, f"w{a.workers}-round{n}-{variant}"))
            rounds += list(EXTENSION)
        env_doc["load_average_at_end"] = list(os.getloadavg())
        for v in snapshots:
            snapshot_checks.append(dict(SI.verify_snapshot(snapshots[v]), after_all_units=True, variant=v))
    except Interrupted as exc:
        cleanup = stop_everything(state, work, src, neutral, a.keep_snapshots)
        doc = {"what": "an interrupted M5 import comparison — nothing of it is reported as measured", "status": "NOT VERIFIED",
               "signal": exc.signame, "interrupted_during": state["label"], "workers": a.workers,
               "units_completed": {v: [u["label"] for u in units[v]] for v in units}, "warmups_completed": sorted(warmups),
               "cleanup": cleanup, "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        (out / f"interrupted-w{a.workers}.json").write_text(json.dumps(doc, indent=1, default=str) + "\n")
        print(f"INTERRUPTED by {exc.signame} during {state['label']}: unit and cluster stopped, snapshots removed — NOT VERIFIED",
              flush=True)
        return 130
    except BaseException:
        stop_everything(state, work, src, neutral, a.keep_snapshots)
        raise
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    stop_everything(state, work, src, neutral, a.keep_snapshots)

    # ---- results ----
    summary = {v: summarise(units[v]) for v in units}
    b, c = summary["baseline"], summary["candidate"]
    ratios = {"median_rows_per_second": ratio(c["rows_per_second"]["median"], b["rows_per_second"]["median"]),
              "median_wall_seconds": ratio(c["wall_seconds"]["median"], b["wall_seconds"]["median"]),
              "median_peak_rss": ratio(c["peak_rss_mb"]["median"], b["peak_rss_mb"]["median"]),
              "median_p95_batch_commit_interval": ratio(c["batch_commit_interval_p95_s"]["median"], b["batch_commit_interval_p95_s"]["median"]),
              "median_p50_batch_commit_interval": ratio(c["batch_commit_interval_p50_s"]["median"], b["batch_commit_interval_p50_s"]["median"]),
              "median_wal_bytes_per_stored_row": ratio(c["wal_bytes_per_stored_row"]["median"], b["wal_bytes_per_stored_row"]["median"]),
              "median_temp_bytes_per_stored_row": ratio(c["temp_bytes_per_stored_row"]["median"], b["temp_bytes_per_stored_row"]["median"]),
              "median_final_database_bytes": ratio(c["final_database_bytes_per_database"]["median"],
                                                   b["final_database_bytes_per_database"]["median"])}
    remaining = {}
    for variant in units:
        for key in ("rows_per_second", "wall_seconds"):
            if summary[variant][key]["relative_range"] > MAX_RELATIVE_RANGE:
                remaining[f"{variant}.{key}"] = round(summary[variant][key]["relative_range"], 4)
    all_units = [u for v in units for u in units[v]]
    same_workload = (len({u["manifest_sha256"] for u in all_units}) == 1 and all_units[0]["manifest_sha256"] == manifest_sha
                     and len({u["rows_expected"] for u in all_units}) == 1
                     and len({(ch["batch_rows"], ch["chunk_rows"]) for u in all_units for ch in u["children"]}) == 1
                     and len({tuple(u["import_args"]) for u in all_units}) == 1
                     and len({u["cluster_system_identifier"] for u in all_units}) == 1)
    correct = all(u["valid"] for u in all_units) and all(s["rows_lost"] == 0 and s["duplicates"] == 0
                                                         and s["failed_or_incomplete_imports"] == 0
                                                         and s["reconciliation_failures"] == 0 for s in summary.values())
    expected_checks = (len(all_units) + len(warmups)) * (1 + a.workers)       # every unit and every importer child, warm-ups included
    gates = {
        "measured_runs_per_variant_at_least_3": {"result": {v: len(units[v]) for v in units},
                                                 "status": "PASS" if all(len(units[v]) >= 3 for v in units) else "FAIL"},
        "source_identity": {"result": f"{len(origin_checks)} of {expected_checks} process import-origin and content checks passed; roots "
                                      f"distinct; {len(snapshot_checks)} snapshot re-verifications, all unchanged: "
                                      f"{all(c['unchanged'] for c in snapshot_checks)}",
                            "status": "PASS" if len(origin_checks) == expected_checks and snapshot_checks
                            and all(c["unchanged"] for c in snapshot_checks) else "NOT VERIFIED"},
        "workload_equivalence": {"result": {"manifest_sha256": manifest_sha, "rows_expected": all_units[0]["rows_expected"],
                                            "batch_rows_chunk_rows": [all_units[0]["children"][0]["batch_rows"], all_units[0]["children"][0]["chunk_rows"]],
                                            "one_cluster": len({u["cluster_system_identifier"] for u in all_units}) == 1},
                                 "status": "PASS" if same_workload else "NOT VERIFIED"},
        "median_throughput": {"result": ratios["median_rows_per_second"], "threshold": ">= 0.90",
                              "status": "PASS" if ratios["median_rows_per_second"] >= BUDGETS["median_rows_per_second_min_ratio"] else "FAIL"},
        "median_peak_rss": {"result": ratios["median_peak_rss"], "threshold": "<= 1.10",
                            "status": "PASS" if ratios["median_peak_rss"] <= BUDGETS["median_peak_rss_max_ratio"] else "FAIL"},
        "median_p95_batch_commit_interval": {"result": ratios["median_p95_batch_commit_interval"], "threshold": "<= 1.10",
                                             "status": "PASS" if ratios["median_p95_batch_commit_interval"]
                                             <= BUDGETS["median_p95_batch_commit_interval_max_ratio"] else "FAIL"},
        "import_success_and_reconciliation": {"result": {"units": len(all_units), "importers": sum(len(u["children"]) for u in all_units),
                                                         "failed_or_incomplete": sum(s["failed_or_incomplete_imports"] for s in summary.values()),
                                                         "rows_lost": sum(s["rows_lost"] for s in summary.values()),
                                                         "duplicates": sum(s["duplicates"] for s in summary.values()),
                                                         "reconciliation_failures": sum(s["reconciliation_failures"] for s in summary.values())},
                                              "status": "PASS" if correct else "FAIL"},
        "variability": {"result": {"first_three_rounds_above_limit": first_batch_variability, "extended": extended,
                                   "after_all_valid_runs_above_limit": remaining, "limit": MAX_RELATIVE_RANGE},
                        "status": "PASS" if not remaining else "NOT VERIFIED"},
    }
    explain = {k: round(ratios[k], 4) for k in ("median_wal_bytes_per_stored_row", "median_temp_bytes_per_stored_row")
               if ratios[k] is not None and ratios[k] > BUDGETS["wal_or_temp_bytes_per_row_explain_above_ratio"]}
    if c["temp_bytes"]["median"] > 0 and b["temp_bytes"]["median"] == 0:
        explain["temp_bytes"] = f"candidate median {c['temp_bytes']['median']} bytes, baseline 0"
    statuses = [g["status"] for g in gates.values()]
    overall = "FAIL" if "FAIL" in statuses else ("NOT VERIFIED" if "NOT VERIFIED" in statuses else "PASS")
    doc = {"what": f"M5 evidence import, candidate working tree against baseline {a.baseline_rev}: {a.workers} concurrent importer(s) per unit",
           "workers": a.workers,
           "execution_model": "independent importer processes, each importing the run into its own database of one shared cluster; "
                              "the importer has no parallel workers inside one import",
           "run_dir": str(run_dir), "manifest_sha256": manifest_sha, "processing_run_id": manifest["processing_run_id"],
           "rows_expected_per_import": all_units[0]["rows_expected"], "rows_expected_by_dataset": all_units[0]["rows_expected_by_dataset"],
           "source_identity_file": str(out / "source-identity.json"),
           "baseline": {"commit": baseline["commit"], "root": baseline["root"], "digest": baseline["digest"]},
           "candidate": {"starting_commit": cand["starting_commit"], "root": cand["root"], "digest": cand["digest"],
                         "modified_or_added_files": cand["modified_or_added_files"]},
           "import_args_for_both_variants": a.import_arg,
           "environment": env_doc, "budgets": BUDGETS, "round_order": [list(o) for o in rounds],
           "warmups": {v: {k: warmups[v][k] for k in ("label", "wall_seconds", "rows_per_second", "valid")} for v in warmups},
           "stale_clusters_swept_at_start": swept, "snapshot_verifications": len(snapshot_checks),
           "snapshots_unchanged_throughout": all(c["unchanged"] for c in snapshot_checks),
           "summary": summary, "ratios_candidate_over_baseline": ratios, "increase_to_explain": explain, "gates": gates,
           "unit_records": {v: [str(runs_dir / f"{u['label']}.json") for u in units[v]] for v in units},
           "status": overall}
    name = f"import-comparison-w{a.workers}"
    (out / f"{name}.json").write_text(json.dumps(doc, indent=1, default=str) + "\n")
    md = [f"# Evidence import, {a.workers} concurrent importer(s): candidate working tree against baseline `{a.baseline_rev[:12]}`", "",
          f"Status: **{overall}**", "",
          f"- baseline `{baseline['commit']}` — `{baseline['root']}` — source digest `{baseline['digest']['sha256']}`",
          f"- candidate: working tree on `{cand['starting_commit']}` with {len(cand['modified_or_added_files'])} modified / added files — "
          f"`{cand['root']}` — source digest `{cand['digest']['sha256']}` (implementation `{cand['digest']['implementation_sha256']}`)",
          f"- {len(origin_checks)} processes reported their import origins; all under their variant's root",
          f"- input `{run_dir}`, manifest SHA-256 `{manifest_sha}`, {all_units[0]['rows_expected']:,} rows per import; "
          f"batch / chunk rows {all_units[0]['children'][0]['batch_rows']:,} / {all_units[0]['children'][0]['chunk_rows']:,}",
          f"- {env_doc['cpu']}, {env_doc['logical_cpus']} logical CPUs, {env_doc['memory_bytes'].get('MemTotal', 0) / 2 ** 30:.2f} GiB; "
          f"{env_doc['os']}; Python {env_doc['python']}; PostgreSQL {env_doc.get('postgresql')}; {env_doc['utc']}", "",
          "| Round | Variant | Wall s | Rows/s | Peak RSS MB | Batches | P50 / P95 batch interval s | WAL GB | WAL B/row | Temp MB | "
          "Commits / rollbacks | DB GB | Load before → after | Import / reconciliation |",
          "|---|---|---:|---:|---:|---:|---|---:|---:|---:|---|---:|---|---|"]
    for n in range(len(rounds)):
        for variant in rounds[n]:
            u = units[variant][n]
            md.append(f"| {n + 1} | {variant} | {u['wall_seconds']:.1f} | {u['rows_per_second']:,.0f} | {u['peak_rss_mb_max_of_workers']:.0f} | "
                      f"{u['batches']} | {u['batch_commit_interval_p50_s']} / {u['batch_commit_interval_p95_s']} | {u['wal_bytes'] / 1e9:.2f} | "
                      f"{u['wal_bytes_per_stored_row']:.0f} | {u['temp_bytes'] / 1e6:.1f} | {u['transactions_committed']} / "
                      f"{u['transactions_rolled_back']} | {max(u['final_database_bytes']) / 1e9:.2f} | "
                      f"{u['system']['load_average_before'][0]:.1f} → {u['system']['load_average_after'][0]:.1f} | "
                      f"{'PASS' if u['valid'] else 'FAIL'} / {'PASS' if u['reconciliation_failures'] == 0 else 'FAIL'} |")
    md += ["", "| Metric | Baseline median (min–max; rel. range) | Candidate median (min–max; rel. range) | Candidate / baseline | Budget | Result |",
           "|---|---|---|---:|---|---|"]

    def row(label, key, rkey, budget, gate, fmt="{:,.1f}"):
        bs, cs = b[key], c[key]

        def cell(s):
            return f"{fmt.format(s['median'])} ({fmt.format(s['min'])}–{fmt.format(s['max'])}; {s['relative_range']:.1%})" \
                if s["relative_range"] is not None else fmt.format(s["median"])
        r = ratios.get(rkey)
        md.append(f"| {label} | {cell(bs)} | {cell(cs)} | {'—' if r is None else f'{r:.3f}'} | {budget} | {gate} |")
    row("Rows per second", "rows_per_second", "median_rows_per_second", "≥ 0.90", gates["median_throughput"]["status"])
    row("Wall seconds", "wall_seconds", "median_wall_seconds", "—", "reported")
    row("Peak RSS MB (largest importer)", "peak_rss_mb", "median_peak_rss", "≤ 1.10", gates["median_peak_rss"]["status"])
    row("P95 batch-commit interval s", "batch_commit_interval_p95_s", "median_p95_batch_commit_interval", "≤ 1.10",
        gates["median_p95_batch_commit_interval"]["status"], "{:.2f}")
    row("P50 batch-commit interval s", "batch_commit_interval_p50_s", "median_p50_batch_commit_interval", "—", "reported", "{:.2f}")
    row("WAL bytes per stored row", "wal_bytes_per_stored_row", "median_wal_bytes_per_stored_row", "explain if > 1.10",
        "to explain" if "median_wal_bytes_per_stored_row" in explain else "within 10 %")
    row("Temporary bytes per stored row", "temp_bytes_per_stored_row", "median_temp_bytes_per_stored_row", "explain if > 1.10",
        "to explain" if any(k.startswith("median_temp") or k == "temp_bytes" for k in explain) else "within 10 %", "{:.3f}")
    row("Final database bytes", "final_database_bytes_per_database", "median_final_database_bytes", "—", "reported", "{:,.0f}")
    md += ["", "Gates: " + "; ".join(f"{k} **{g['status']}**" for k, g in gates.items()), "",
           f"Variability: first three rounds above {MAX_RELATIVE_RANGE:.0%}: {first_batch_variability or 'none'}; extended: {extended}; "
           f"after all valid runs: {remaining or 'none'}.", "",
           f"Importer phases, median seconds — baseline: `{json.dumps({k: round(v, 1) for k, v in b['importer_phase_seconds_median'].items()})}`; "
           f"candidate: `{json.dumps({k: round(v, 1) for k, v in c['importer_phase_seconds_median'].items()})}`", ""]
    (out / f"{name}.md").write_text("\n".join(md) + "\n")
    print(json.dumps({"status": overall, "ratios": {k: (None if v is None else round(v, 4)) for k, v in ratios.items()},
                      "gates": {k: g["status"] for k, g in gates.items()}}), flush=True)
    return {"PASS": 0, "FAIL": 1, "NOT VERIFIED": 3}[overall]  # nosec B105  # "PASS" is a gate status mapped to the exit code 0, not a password


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SI.SourceIdentityError as exc:
        print(f"SOURCE IDENTITY NOT PROVEN — nothing is reported as measured: {exc}", file=sys.stderr)
        sys.exit(1)
