"""One measured evidence import into a fresh database of an EXISTING disposable cluster — the unit of work of
dev/m5/compare_import.py. Run with PYTHONPATH pointing at the tree to measure (this script itself uses only what
M5.1a and M5.1b both provide), so the same procedure measures both.

    python dev/m5/_import_once.py --cluster-dir DIR --port PORT --database NAME --run-dir RUN --out FILE.json [--import-args …]

The database is provisioned and migrated by the measured tree (ops/db provision, twin/migrate apply), the importer
runs as a separate process (`python -m PE.twin.identity import`, twin_worker, through the readiness gate), and the
database is dropped afterwards unless --keep-database.
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as X  # noqa: E402

import PE  # noqa: E402
from PE.twin import migrate as M  # noqa: E402
from PE.twin.identity import IMPORTER_VERSION  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster-dir", required=True, type=Path)
    ap.add_argument("--port", required=True, type=int)
    ap.add_argument("--database", required=True)
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--label", default="")
    ap.add_argument("--keep-database", action="store_true")
    ap.add_argument("import_args", nargs="*")
    a = ap.parse_args()
    cluster = X.BenchCluster.attach(a.cluster_dir, a.port)
    db = X.new_database(cluster, a.database)
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    env["TWIN_DATABASE_URL"] = db.url("twin_worker")
    log = a.out.with_suffix(".stderr")

    def snapshot():
        with db.superuser().connect() as c:
            lsn = int(c.execute(text("SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')")).scalar())
            st = c.execute(text("""SELECT temp_files, temp_bytes, xact_commit, xact_rollback, tup_inserted FROM pg_stat_database
                                    WHERE datname = current_database()""")).one()
            size = c.execute(text("SELECT pg_database_size(current_database())")).scalar()
        return lsn, tuple(st), int(size)
    lsn0, st0, size0 = snapshot()
    load0 = os.getloadavg()
    t0 = time.perf_counter()
    with open(log, "w") as err:
        proc = subprocess.run([sys.executable, "-m", "PE.twin.identity", "import", str(a.run_dir), *a.import_args], env=env,
                              stdout=subprocess.PIPE, stderr=err, text=True)
    wall = time.perf_counter() - t0
    child_rss_mb = round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024.0, 1)
    time.sleep(1.0)                                    # let the statistics collector catch up
    lsn1, st1, size1 = snapshot()
    doc = {"label": a.label, "tree": str(Path(PE.__file__).resolve().parent), "importer_version": IMPORTER_VERSION,
           "schema_version": M.latest_version(), "exit_status": proc.returncode, "wall_seconds": round(wall, 3),
           "importer_process_peak_rss_mb": child_rss_mb, "wal_bytes": lsn1 - lsn0, "database_bytes_before": size0,
           "database_bytes_after": size1, "database_growth_bytes": size1 - size0,
           "temp_files": st1[0] - st0[0], "temp_bytes": st1[1] - st0[1], "transactions_committed": st1[2] - st0[2],
           "transactions_rolled_back": st1[3] - st0[3], "load_average_before": list(load0), "load_average_after": list(os.getloadavg()),
           "import_args": a.import_args}
    if proc.returncode == 0:
        rep = json.loads(proc.stdout)
        rows = sum(d["rows_read"] for d in rep["datasets"])
        doc.update(outcome=rep["outcome"], status=rep["status"], rows=rows, rows_per_second=round(rows / wall, 1),
                   importer_seconds=rep["seconds"], importer_reported_peak_rss_mb=rep["peak_rss_mb"],
                   reconciliation_status=(rep.get("reconciliation") or {}).get("status"),
                   per_dataset_seconds={d["path"]: d["seconds"] for d in rep["datasets"]},
                   batch_rows=rep["batch_rows"], chunk_rows=rep["chunk_rows"])
    else:
        doc.update(outcome="failed", status="FAIL", stderr_tail=log.read_text()[-2000:])
    if not a.keep_database:
        cluster.admin(f'DROP DATABASE IF EXISTS "{a.database}" WITH (FORCE)')
    a.out.write_text(json.dumps(doc, indent=1) + "\n")
    print(json.dumps({k: doc.get(k) for k in ("label", "importer_version", "status", "wall_seconds", "rows_per_second",
                                               "importer_process_peak_rss_mb")}))
    return 0 if doc["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
