"""Cost of the M5.1 triggers on the existing M2 bulk-asset path (assignment §13.4): the same insertion of N
simulated assets with their footprints (twin/tests/helpers.insert_assets_with_footprints, as `twin_worker`), on a
database at schema version 5 (before M5.1) and on one at the latest version, alternating, `--repetitions` times.
At the latest version every asset insert also writes the identifier ledger (statement trigger) and a lineage /
lifecycle trigger exists on updates; the deferred admission check does not fire for simulated assets."""
from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as X  # noqa: E402

from PE.twin.tests.helpers import insert_assets_with_footprints, points, simulated_provenance  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--work", type=Path, default=None)
    ap.add_argument("--assets", type=int, default=20_000)
    ap.add_argument("--repetitions", type=int, default=5)
    a = ap.parse_args()
    X.require_own_checkout()
    out = X.guard_out(a.out)
    cluster = X.BenchCluster(X.guard_out(a.work or out / "pg")).start()
    doc = {"what": "M2 bulk-asset insert, before (schema 5) and after (schema 7) the M5.1 triggers", "assets_per_run": a.assets,
           "environment": X.environment(cluster), "runs": []}
    try:
        times = {"schema_5": [], "schema_7": []}
        for rep in range(a.repetitions + 1):                      # repetition 0 is the warm-up
            for label, target in (("schema_5", 5), ("schema_7", None)) if rep % 2 == 0 else (("schema_7", None), ("schema_5", 5)):
                name = f"twin_reg_{label}_{rep}"
                db = X.new_database(cluster, name, target=target)
                pts = points(a.assets, seed=rep)
                with db.worker().begin() as c:
                    prov = simulated_provenance(c)
                eng = db.worker()
                t0 = time.perf_counter()
                with eng.begin() as c:
                    insert_assets_with_footprints(c, prov, pts)
                secs = time.perf_counter() - t0
                eng.dispose()
                with db.superuser().connect() as c:
                    n = c.execute(text("SELECT count(*) FROM asset")).scalar()
                    ledger = c.execute(text("SELECT count(*) FROM wsp_identity_ledger")).scalar() if target is None else None
                cluster.admin(f'DROP DATABASE "{name}" WITH (FORCE)')
                if rep:
                    times[label].append(secs)
                doc["runs"].append({"repetition": rep, "schema": label, "seconds": round(secs, 3), "assets": n, "ledger_rows": ledger,
                                    "measured": bool(rep)})
        med5, med7 = statistics.median(times["schema_5"]), statistics.median(times["schema_7"])
        doc["median_seconds"] = {"schema_5": round(med5, 3), "schema_7": round(med7, 3)}
        doc["assets_per_second"] = {"schema_5": round(a.assets / med5), "schema_7": round(a.assets / med7)}
        doc["change_percent"] = round((med7 - med5) / med5 * 100, 1)
        doc["status"] = "MEASURED"
    finally:
        cluster.stop()
    X.write_json(out / "asset-insert-regression.json", doc)
    print(doc["median_seconds"], doc["assets_per_second"], f"{doc['change_percent']} %")
    return 0


if __name__ == "__main__":
    sys.exit(main())
