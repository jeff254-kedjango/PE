"""ONE measured unit of the M5 import comparison (M5.1c): `--workers` importer processes at the same time, each
importing the same run directory into its OWN freshly provisioned database of an existing disposable cluster.

It is started by dev/m5/compare_import.py from a neutral directory, with PYTHONPATH naming exactly one variant root.
It uses only what the M5.1a baseline and every later tree provide (PE.twin.tests.conftest, PE.ops.db.privileges), so
the same file measures every variant; whatever it imports from the package — and whatever every importer child
imports — is REPORTED with its file path, and the driver checks those paths against the variant root.

  provision   one database per worker, provisioned and migrated by the variant's own code (ops/db provision,
              twin/migrate apply) — a baseline database is a baseline schema
  initial     before any importer starts, every database is VERIFIED to be at the variant's latest schema version
              with every evidence, identity and staging table empty (verify_initial_state); otherwise the unit stops
  import      `python _child_bootstrap.py PE.twin.identity import RUN_DIR …` per worker, as twin_worker through the
              readiness gate, all started together; per child: exit status, wall time, peak RSS (wait4 rusage)
  measured    cluster WAL bytes; per database: size, temporary files and bytes, transactions committed / rolled back,
              batches and the intervals between their commits, rows read / stored, the importer's own phase timings
  verified    by the unit itself, independently of the importer's report: rows of every evidence table against the
              manifest (lost rows), logical duplicates, rows left in staging, the import status, no identity created
  cleanup     the databases are dropped (one unit's data on disk at a time)

Output: one JSON document (--out). Exit status 0 only if every import completed and reconciled.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess  # nosec B404  # starts only this interpreter on the driver's --bootstrap script (the importer children); list argv, no shell
import sys
import threading
import time
from pathlib import Path

import psycopg2

import PE
from PE.ops.db import privileges as P
from PE.twin import migrate as M
from PE.twin.tests import conftest as C

SUPERUSER = "pgbench"
# dataset of the run manifest → the table one of its rows becomes (independent of the importer's own mapping)
TABLE_OF = {"source_occurrences": "m4_source_occurrence", "source_footprints": "m4_source_footprint",
            "rejected_records": "m4_rejected_record", "building_candidates": "m4_candidate",
            "candidate_members": "m4_candidate_member", "match_pairs": "m4_match_pair",
            "shared_origin_pairs": "m4_shared_origin_pair", "coverage_flags": "m4_coverage_flag"}
DIAGNOSTIC = ("osm_relations", "osm_relation_members", "h3_r9_frame")
REGISTER_ONLY = ("county_boundaries",)
STAGING = ("m4_stage_occurrence", "m4_stage_footprint", "m4_stage_rejected", "m4_stage_candidate", "m4_stage_member",
           "m4_stage_pair", "m4_stage_shared_origin", "m4_stage_coverage_flag", "m4_stage_diagnostic")
IDENTITY = ("asset", "asset_xref", "identity_admission", "identity_decision", "wsp_identity_ledger", "identity_policy")
# Tables that must be empty in a database before an import is measured (they exist in every schema from version 7).
MUST_BE_EMPTY = ("m4_run", "m4_import", "m4_import_dataset", "m4_import_batch", "m4_import_event", "source_release", "source_file",
                 "source_record", "m4_source_occurrence", "m4_source_footprint", "m4_footprint_key", "m4_rejected_record",
                 "m4_candidate", "m4_candidate_member", "m4_match_pair", "m4_shared_origin_pair", "m4_coverage_flag",
                 "m4_diagnostic_record", "dataset_generation", "processing_run", "processing_input", "provenance",
                 "asset", "asset_xref", "asset_geometry_version", "asset_lineage", "wsp_identity_ledger", "identity_decision",
                 "identity_admission", "identity_admission_member", "match_label_set",
                 "match_label") + STAGING
# 2026-12-04: identity_policy and match_validation are no longer in this list. They are owner-approved REFERENCE data
# (like data_source): migration 0015 installs the D-1 admission policies and the D-2 authorisation, so they are not
# empty in a freshly migrated database — and an import never writes them.
DUPLICATES = {"source_record (file, locator)": "SELECT 1 FROM source_record GROUP BY file_no, source_locator HAVING count(*) > 1",
              "m4_match_pair (run, footprint pair)": "SELECT 1 FROM m4_match_pair GROUP BY run_no, a_footprint_id, b_footprint_id HAVING count(*) > 1",
              "m4_candidate_member (run, footprint)": "SELECT 1 FROM m4_candidate_member GROUP BY run_no, footprint_id HAVING count(*) > 1",
              "m4_source_footprint (run, source record)": "SELECT 1 FROM m4_source_footprint GROUP BY run_no, source_record_key HAVING count(*) > 1"}


def _entry_digest(path: str):
    """sha256(<git mode>\\0<bytes>) — the rule of source_identity.entry_digest (restated: this file imports no harness)."""
    try:
        if os.path.islink(path):
            return hashlib.sha256(b"120000\0" + os.readlink(path).encode()).hexdigest()
        h = hashlib.sha256((b"100755" if os.stat(path).st_mode & 0o100 else b"100644") + b"\0")
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()
    except OSError:
        return None


def own_origins() -> dict:
    mods = {n: getattr(m, "__file__", None) for n, m in sorted(sys.modules.items()) if m is not None and (n == "PE" or n.startswith("PE."))}
    return {"pid": os.getpid(), "cwd": os.getcwd(), "executable": sys.executable, "sys_path": list(sys.path),
            "module_sha256": {n: _entry_digest(f) for n, f in mods.items() if f},
            "python": {"executable": sys.executable, "version": sys.version, "prefix": sys.prefix},
            "pythonpath_env": os.environ.get("PYTHONPATH"), "package_path": [str(p) for p in PE.__path__], "modules": mods}


def nearest_rank(values: list[float], p: float):
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(p / 100 * len(s)) - 1))]


def meminfo() -> dict:
    out = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            if k in ("MemAvailable", "SwapFree", "MemTotal"):
                out[k] = int(v.split()[0]) * 1024
    return out


def cpu_times() -> tuple[int, int]:
    with open("/proc/stat") as f:
        parts = [int(x) for x in f.readline().split()[1:]]
    idle = parts[3] + parts[4]
    return sum(parts), idle


def verify_initial_state(con, expected_version: int) -> dict:
    """The state a measured import must start from: the expected schema version and nothing in any evidence, identity or
    staging table. Returns the facts and a status; the unit refuses to measure from anything else."""
    with con.cursor() as cur:
        cur.execute("SELECT max(version) FROM twin_schema_migrations")
        version = cur.fetchone()[0]
        counts = {}
        for t in MUST_BE_EMPTY:
            cur.execute(f"SELECT count(*) FROM {t}")                                      # nosec B608  # t iterates the module literal MUST_BE_EMPTY (table names written above, incl. STAGING); no value from outside
            counts[t] = cur.fetchone()[0]
    rows = sum(counts.values())
    return {"status": "PASS" if version == expected_version and rows == 0 else "FAIL", "schema_version": version,
            "expected_schema_version": expected_version, "tables_checked": len(counts),
            "rows_in_evidence_identity_and_staging_tables": rows, "non_empty": {t: n for t, n in counts.items() if n}}


def connect(port: int, db: str, user: str = SUPERUSER):
    con = psycopg2.connect(host="127.0.0.1", port=port, dbname=db, user=user)
    con.autocommit = True
    return con


def one(con, sql: str, params=None):
    with con.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
        return row[0] if row else None


def db_snapshot(con) -> dict:
    with con.cursor() as cur:
        cur.execute("""SELECT temp_files, temp_bytes, xact_commit, xact_rollback, tup_inserted, pg_database_size(current_database())
                         FROM pg_stat_database WHERE datname = current_database()""")
        r = cur.fetchone()
    return dict(zip(("temp_files", "temp_bytes", "xact_commit", "xact_rollback", "tup_inserted", "database_bytes"), map(int, r)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster-dir", required=True, type=Path)
    ap.add_argument("--port", required=True, type=int)
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--label", required=True)
    ap.add_argument("--variant", required=True)
    ap.add_argument("--variant-root", required=True, type=Path)
    ap.add_argument("--bootstrap", required=True, type=Path)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--keep-databases", action="store_true")
    ap.add_argument("import_args", nargs="*")
    a = ap.parse_args()
    logs = a.out.parent
    manifest_bytes = (a.run_dir / "run-manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    expected = {}
    for o in manifest["outputs"]:
        if o["dataset"] not in REGISTER_ONLY:
            expected[o["dataset"]] = expected.get(o["dataset"], 0) + int(o["rows"])
    expected_rows = sum(expected.values())

    cluster = C.Cluster.__new__(C.Cluster)
    cluster.bin, cluster.dir, cluster.port, cluster.superuser = C.pg_bin(), a.cluster_dir, a.port, SUPERUSER
    names = [f"{a.label}_w{i}".replace("-", "_") for i in range(a.workers)]
    dbs = []
    for name in names:
        C.provision(cluster, name)
        db = C.TwinDB(cluster, name, P.TWIN)
        db.migrate()
        dbs.append(db)
    admin = connect(a.port, "postgres")
    cons = [connect(a.port, n) for n in names]
    initial = [dict(verify_initial_state(c, M.latest_version()), database=n) for c, n in zip(cons, names)]
    if any(st["status"] != "PASS" for st in initial):
        a.out.write_text(json.dumps({"label": a.label, "variant": a.variant, "valid": False, "initial_state": initial,
                                     "unit_origins": own_origins(), "error": "a database did not start empty at the expected version"},
                                    indent=1, default=str) + "\n")
        print(json.dumps({"label": a.label, "valid": False, "initial_state": initial}))
        return 1
    with admin.cursor() as cur:
        cur.execute("CHECKPOINT")
    time.sleep(1.0)
    before = [db_snapshot(c) for c in cons]
    lsn0 = int(one(admin, "SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')"))
    load0, mem0, cpu0 = os.getloadavg(), meminfo(), cpu_times()

    # ---- the imports: all workers started together ----
    stop = threading.Event()
    low = {"MemAvailable": mem0["MemAvailable"], "SwapFree": mem0.get("SwapFree", 0), "load_1min_max": load0[0]}

    def watch():
        while not stop.wait(1.0):
            m = meminfo()
            low["MemAvailable"] = min(low["MemAvailable"], m["MemAvailable"])
            low["SwapFree"] = min(low["SwapFree"], m.get("SwapFree", 0))
            low["load_1min_max"] = max(low["load_1min_max"], os.getloadavg()[0])
    children: list[dict] = []
    t_start = time.perf_counter()
    for i, db in enumerate(dbs):
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "DATABASE_URL", "TWIN_MIGRATION_DATABASE_URL")}
        origins = logs / f"{a.label}.w{i}.origins.json"
        env.update(PYTHONPATH=str(a.variant_root), TWIN_DATABASE_URL=db.url("twin_worker"), PE_IMPORT_ORIGINS_OUT=str(origins),
                   PYTHONUNBUFFERED="1")
        out_f, err_f = open(logs / f"{a.label}.w{i}.stdout", "wb"), open(logs / f"{a.label}.w{i}.stderr", "wb")
        cmd = [sys.executable, str(a.bootstrap), "PE.twin.identity", "import", str(a.run_dir), *a.import_args]
        proc = subprocess.Popen(cmd, env=env, cwd=str(a.bootstrap.parent), stdout=out_f, stderr=err_f, stdin=subprocess.DEVNULL)  # nosec B603  # cmd (line above) is a list, no shell: sys.executable, the --bootstrap script and --run-dir given by the driver, literal module and command, the importer arguments the operator passed after "--"
        children.append({"worker": i, "database": names[i], "pid": proc.pid, "cmd": cmd, "origins_file": str(origins),
                         "stdout": out_f.name, "stderr": err_f.name, "_files": (out_f, err_f)})
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()

    def reap(child):
        _pid, status, ru = os.wait4(child["pid"], 0)
        child["wall_seconds"] = round(time.perf_counter() - t_start, 3)
        child["exit_status"] = os.waitstatus_to_exitcode(status)
        child["peak_rss_mb"] = round(ru.ru_maxrss / 1024.0, 1)
        child["cpu_user_s"], child["cpu_system_s"] = round(ru.ru_utime, 2), round(ru.ru_stime, 2)
    threads = [threading.Thread(target=reap, args=(c,)) for c in children]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.perf_counter() - t_start
    stop.set()
    watcher.join()
    for c in children:
        for f in c.pop("_files"):
            f.close()
    load1, cpu1 = os.getloadavg(), cpu_times()
    lsn1 = int(one(admin, "SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')"))
    time.sleep(1.5)                                    # the statistics collector reports with a short delay
    after = [db_snapshot(c) for c in cons]

    # ---- per worker: the importer's report, the batches, and the unit's own verification ----
    ok = True
    for i, (child, con) in enumerate(zip(children, cons)):
        try:
            child["origins"] = json.loads(Path(child["origins_file"]).read_text())
        except (OSError, ValueError):
            child["origins"] = None
        rep = None
        if child["exit_status"] == 0:
            try:
                rep = json.loads(Path(child["stdout"]).read_text())
            except ValueError:
                rep = None
        child["stderr_tail"] = Path(child["stderr"]).read_text(errors="replace")[-1500:] if rep is None else None
        if rep is not None:
            child.update(outcome=rep["outcome"], status=rep["status"], resumed=rep.get("resumed"),
                         reconciliation_status=(rep.get("reconciliation") or {}).get("status"),
                         importer_reported_peak_rss_mb=rep.get("peak_rss_mb"), importer_phase_seconds=rep.get("seconds"),
                         batch_rows=rep.get("batch_rows"), chunk_rows=rep.get("chunk_rows"), manifest_sha256=rep.get("manifest_sha256"),
                         processing_run_id=rep.get("processing_run_id"),
                         rows_read=sum(d["rows_read"] for d in rep["datasets"]), rows_stored=sum(d["rows_inserted"] for d in rep["datasets"]),
                         rows_already_present=sum(d["rows_existing"] for d in rep["datasets"]),
                         importer_integrity_nonzero={k: v for k, v in ((rep.get("reconciliation") or {}).get("integrity") or {}).items() if v},
                         per_dataset_seconds={d["path"]: d["seconds"] for d in rep["datasets"]})
        else:
            child.update(outcome="failed", status="FAIL", reconciliation_status=None, rows_read=0, rows_stored=0)
        with con.cursor() as cur:
            cur.execute("SET statement_timeout = 0")
            cur.execute("SELECT status, rows_checkpointed, rows_expected FROM v_m4_import_status")
            st = cur.fetchall()
            cur.execute("SELECT extract(epoch FROM i.started_at) FROM m4_import i")
            started = [float(r[0]) for r in cur.fetchall()]
            cur.execute("SELECT extract(epoch FROM committed_at), rows_read, rows_inserted FROM m4_import_batch ORDER BY committed_at")
            batches = cur.fetchall()
            stored = {}
            for ds, table in TABLE_OF.items():
                cur.execute(f"SELECT count(*) FROM {table}")  # nosec B608  # table is a value of the module literal TABLE_OF (table names written above)
                stored[ds] = cur.fetchone()[0]
            cur.execute("SELECT dataset, count(*) FROM m4_diagnostic_record GROUP BY 1")
            stored.update({k: v for k, v in cur.fetchall()})
            dup = {}
            for label, sql in DUPLICATES.items():
                cur.execute(f"SELECT count(*) FROM ({sql}) x")  # nosec B608  # sql is one of the literal SELECT statements of the module constant DUPLICATES
                dup[label] = cur.fetchone()[0]
            staging = 0
            for t in STAGING:
                cur.execute(f"SELECT count(*) FROM {t}")  # nosec B608  # t iterates the module literal STAGING (staging table names written above)
                staging += cur.fetchone()[0]
            identity = {}
            for t in IDENTITY:
                cur.execute(f"SELECT count(*) FROM {t}")  # nosec B608  # t iterates the module literal IDENTITY (identity table names written above)
                identity[t] = cur.fetchone()[0]
            # transactions still open by a CLIENT (the importer has exited: none may remain). Background workers
            # (autovacuum) are not clients; a backend that is just ending gets a few seconds to go.
            for _ in range(20):
                cur.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid() "
                            "AND backend_type = 'client backend' AND xact_start IS NOT NULL")
                open_tx = cur.fetchone()[0]
                if open_tx == 0:
                    break
                time.sleep(0.5)
            cur.execute("SELECT count(*) FROM pg_prepared_xacts WHERE database = current_database()")
            open_tx += cur.fetchone()[0]
        times = [float(b[0]) for b in batches]
        marks = (started[:1] if started else []) + times
        intervals = [round(marks[k + 1] - marks[k], 3) for k in range(len(marks) - 1)]
        lost = {ds: expected.get(ds, 0) - int(stored.get(ds, 0)) for ds in sorted(set(expected) | set(stored))}
        child.update(
            import_status=st[0][0] if len(st) == 1 else f"{len(st)} imports", rows_checkpointed=int(st[0][1]) if st else 0,
            rows_expected_by_import=int(st[0][2]) if st else 0, batches=len(batches),
            batch_rows_stored=int(sum(b[2] for b in batches)),
            batch_commit_interval_s={"n": len(intervals), "p50": nearest_rank(intervals, 50), "p95": nearest_rank(intervals, 95),
                                     "max": max(intervals) if intervals else None,
                                     "definition": "seconds between consecutive batch commits of the import (m4_import_batch.committed_at); "
                                                   "the first is measured from the import's started_at; nearest-rank percentiles"},
            rows_stored_by_table=stored, rows_lost_by_dataset={k: v for k, v in lost.items() if v},
            rows_lost=sum(v for v in lost.values() if v > 0), rows_unexpected=sum(-v for v in lost.values() if v < 0),
            duplicate_logical_records=dup, duplicates=sum(dup.values()), staging_rows_left=staging, identity_rows=identity,
            client_transactions_still_open_after_the_import=open_tx,
            database={k: after[i][k] - before[i][k] for k in ("temp_files", "temp_bytes", "xact_commit", "xact_rollback")}
            | {"database_bytes_before": before[i]["database_bytes"], "database_bytes_after": after[i]["database_bytes"]})
        good = (child["exit_status"] == 0 and child.get("status") == "PASS" and child.get("outcome") == "completed"
                and child.get("reconciliation_status") == "PASS" and child["import_status"] == "complete"
                and child["rows_read"] == child["rows_stored"] == expected_rows == child["rows_checkpointed"]
                and child["batch_rows_stored"] == expected_rows and child["rows_lost"] == 0 and child["rows_unexpected"] == 0
                and child["duplicates"] == 0 and staging == 0 and open_tx == 0 and not any(identity.values())
                and child.get("rows_already_present") == 0 and child.get("manifest_sha256") == hashlib.sha256(manifest_bytes).hexdigest())
        child["valid"] = bool(good)
        ok = ok and good
    for c in cons:
        c.close()
    if not a.keep_databases:
        for n in names:
            with admin.cursor() as cur:
                cur.execute(f'DROP DATABASE IF EXISTS "{n}" WITH (FORCE)')
    admin.close()

    rows_stored = sum(c["rows_stored"] for c in children)
    intervals_p95 = [c["batch_commit_interval_s"]["p95"] for c in children if c["batch_commit_interval_s"]["p95"] is not None]
    intervals_p50 = [c["batch_commit_interval_s"]["p50"] for c in children if c["batch_commit_interval_s"]["p50"] is not None]
    busy = None
    if cpu1[0] > cpu0[0]:
        busy = round(1 - (cpu1[1] - cpu0[1]) / (cpu1[0] - cpu0[0]), 4)
    doc = {
        "label": a.label, "variant": a.variant, "variant_root": str(a.variant_root), "workers": a.workers, "valid": bool(ok),
        "unit_origins": own_origins(), "schema_version": M.latest_version(), "initial_state": initial,
        "run_dir": str(a.run_dir), "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "processing_run_id": manifest["processing_run_id"], "rows_expected": expected_rows, "rows_expected_by_dataset": expected,
        "import_args": a.import_args, "wall_seconds": round(wall, 3), "rows_read": sum(c["rows_read"] for c in children),
        "rows_stored": rows_stored, "rows_per_second": round(rows_stored / wall, 1) if wall else None,
        "peak_rss_mb_max_of_workers": max(c["peak_rss_mb"] for c in children),
        "peak_rss_mb_sum_of_workers": round(sum(c["peak_rss_mb"] for c in children), 1),
        "batches": sum(c["batches"] for c in children),
        "batch_commit_interval_p50_s": max(intervals_p50) if intervals_p50 else None,
        "batch_commit_interval_p95_s": max(intervals_p95) if intervals_p95 else None,
        "batch_interval_note": "per worker: P50 / P95 of its own batch-commit intervals; the unit reports the largest across workers",
        "wal_bytes": lsn1 - lsn0, "wal_bytes_per_stored_row": round((lsn1 - lsn0) / rows_stored, 2) if rows_stored else None,
        "temp_files": sum(c["database"]["temp_files"] for c in children), "temp_bytes": sum(c["database"]["temp_bytes"] for c in children),
        "temp_bytes_per_stored_row": round(sum(c["database"]["temp_bytes"] for c in children) / rows_stored, 4) if rows_stored else None,
        "transactions_committed": sum(c["database"]["xact_commit"] for c in children),
        "transactions_rolled_back": sum(c["database"]["xact_rollback"] for c in children),
        "final_database_bytes": [c["database"]["database_bytes_after"] for c in children],
        "rows_lost": sum(c["rows_lost"] for c in children), "duplicates": sum(c["duplicates"] for c in children),
        "failed_or_incomplete_imports": sum(1 for c in children if not c["valid"]),
        "reconciliation_failures": sum(1 for c in children if c.get("reconciliation_status") != "PASS"),
        "system": {"load_average_before": list(load0), "load_average_after": list(load1), "load_1min_max_during": round(low["load_1min_max"], 2),
                   "cpu_busy_fraction_during": busy, "mem_available_before_bytes": mem0["MemAvailable"],
                   "mem_available_min_during_bytes": low["MemAvailable"],
                   "swap_used_during_bytes": max(0, mem0.get("SwapFree", 0) - low["SwapFree"])},
        "cluster_system_identifier": cluster.system_identifier() if hasattr(cluster, "system_identifier") else None,
        "utc_end": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "children": children,
    }
    tmp = a.out.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1, default=str) + "\n")
    os.replace(tmp, a.out)
    print(json.dumps({k: doc[k] for k in ("label", "variant", "workers", "valid", "wall_seconds", "rows_per_second",
                                          "peak_rss_mb_max_of_workers", "batch_commit_interval_p95_s")}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
