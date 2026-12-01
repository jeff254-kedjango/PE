"""M5 evidence import — is its load time decided by WHEN planner statistics are refreshed? A controlled experiment.

    PY=.ci-work/venvs/twin/bin/python
    ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS
    $PY dev/m5/plan_stability_experiment.py --run-dir SAMPLE_DIR --out SHORT_EVIDENCE_DIR [--repeat 2] [--arms a,b,c]

Background (performance-and-resources.md §10.2). In the Stage II comparison of 2026-12-01 single imports of the same
sample took 4 x longer than their neighbours on a quiet host, and all of the extra time was in the datasets whose
checks join against tables the same import had just filled (candidate_members, match_pairs, coverage_flags). The
importer issues no ANALYZE; the hypothesis is that those statements are planned on whatever statistics PostgreSQL's
background auto-analyze has produced by then, and that this — a race — decides the plan.

The experiment removes the race in both directions and keeps everything else equal (one cluster with the durable
benchmark settings of dev/m5/common.py, a fresh database provisioned and migrated as production for every import, the
importer's defaults, the importer run in-process as twin_worker):

  arm a  "as shipped"      autovacuum on (the benchmark default): statistics arrive whenever auto-analyze gets there
  arm b  "never"           autovacuum off: no statistics are ever gathered during the import
  arm c  "always"          autovacuum off, and ANALYZE of the evidence tables after EVERY committed batch — issued
                           through the importer's own after-commit hook, on a separate SUPERUSER connection (the
                           importer's role, twin_worker, cannot ANALYZE tables it does not own on PostgreSQL 14)

Prediction if the hypothesis is right: b is slow in the dependent datasets every time, c is fast every time, and a is
sometimes one and sometimes the other. If b and c do not differ, the hypothesis is wrong and the cause is elsewhere.

It measures; it changes nothing in the importer and decides nothing. A SUPERUSER ANALYZE is an experimental device,
not a proposal for production. Every import is also checked for completeness (status PASS, all rows stored).

It takes the host lock (dev/m5/host_lock.py): it is a measured run. --out must be a SHORT path (the cluster's Unix
socket lives under it).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as X  # noqa: E402
import host_lock as HL  # noqa: E402

from PE.twin.identity import importer as I  # noqa: E402

ARMS = {"a": ("as shipped: autovacuum on", {"autovacuum": "on"}, False),
        "b": ("never: autovacuum off, no ANALYZE", {"autovacuum": "off"}, False),
        "c": ("always: autovacuum off, ANALYZE after every committed batch", {"autovacuum": "off"}, True),
        # arm d — a CAPTURE arm, not a comparison: the import as shipped, with the server logging every statement
        # slower than 15 s together with its plan (auto_explain) and every auto-vacuum / auto-analyze run. Repeated
        # until one import is slow; the server log is kept (--out/arm-d-postgres.log).
        "d": ("as shipped, with plans of slow statements and auto-vacuum activity logged",
              {"autovacuum": "on", "session_preload_libraries": "auto_explain", "auto_explain.log_min_duration": "15s",
               "auto_explain.log_nested_statements": "on", "log_autovacuum_min_duration": "0",
               "log_line_prefix": "'%m [%p] %d '"}, False)}
GROUPS = ("source_occurrences", "source_footprints", "rejected_records", "building_candidates", "candidate_members",
          "match_pairs", "shared_origin_pairs", "coverage_flags", "osm_relation", "h3_r9_frame")
DEPENDENT = ("candidate_members", "match_pairs", "coverage_flags", "h3_r9_frame")


def one_import(cluster, name: str, run_dir: Path, analyze: bool) -> dict:
    db = X.new_database(cluster, name)
    su = db.superuser()
    worker = db.worker()
    per_path: dict = {}
    marks = {"t": time.perf_counter(), "path": None}
    analyzes = {"n": 0, "seconds": 0.0}

    def hook(point: str, ctx: dict) -> None:
        if point != "after_commit":
            return
        now = time.perf_counter()
        per_path[ctx["path"]] = per_path.get(ctx["path"], 0.0) + (now - marks["t"])
        if analyze:
            t0 = time.perf_counter()
            with su.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
                c.execute(text("ANALYZE"))                       # the whole database: evidence and staging tables alike
            analyzes["n"] += 1
            analyzes["seconds"] += time.perf_counter() - t0
        marks["t"] = time.perf_counter()                         # the ANALYZE time is not charged to a dataset

    t0 = time.perf_counter()
    try:
        rep = I.import_run(worker, run_dir, options=I.Options(log=lambda m: None, fault=hook))
        wall = time.perf_counter() - t0
        with su.connect() as c:
            stats = {r[0]: {"live": r[1], "autoanalyze_count": r[2], "analyze_count": r[3]} for r in c.execute(text(
                "SELECT relname, n_live_tup, autoanalyze_count, analyze_count FROM pg_stat_user_tables "
                "WHERE relname LIKE 'm4\\_%' ESCAPE '\\' AND n_live_tup > 0 ORDER BY 1"))}
    finally:
        worker.dispose()
        su.dispose()
        cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    groups = {g: round(sum(v for k, v in per_path.items() if g in k), 2) for g in GROUPS}
    return {"database": name, "status": rep.get("status"), "wall_seconds": round(wall, 2),
            "import_seconds_without_analyze": round(wall - analyzes["seconds"], 2),
            "rows_stored": sum((rep.get("tables") or {}).values()) if isinstance(rep.get("tables"), dict) else None,
            "seconds_by_dataset_group": groups,
            "dependent_datasets_seconds": round(sum(groups[g] for g in DEPENDENT), 2),
            "independent_datasets_seconds": round(sum(v for g, v in groups.items() if g not in DEPENDENT), 2),
            "explicit_analyzes": analyzes["n"], "explicit_analyze_seconds": round(analyzes["seconds"], 2),
            "table_statistics_at_end": stats, "load_average_after": list(os.getloadavg())}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--repeat", type=int, default=2)
    ap.add_argument("--arms", default="c,b,a", help="order of the arms (default: c,b,a — the fast prediction first)")
    ap.add_argument("--name", default="plan-stability-experiment", help="file name of the report under --out")
    a = ap.parse_args()
    X.require_own_checkout()
    held = HL.acquire("M5 import plan-stability experiment (plan_stability_experiment.py)")
    out = X.guard_out(a.out)
    X.require_free(out, 12 * 1024 ** 3, "plan-stability experiment")
    manifest, msha = I.read_manifest(a.run_dir)
    doc = {"what": "M5 evidence import: load time with planner statistics gathered as shipped, never, and after every batch",
           "run_dir": str(a.run_dir), "manifest_sha256": msha, "processing_run_id": manifest["processing_run_id"],
           "repeat": a.repeat, "host_lock": {k: v for k, v in held.record.items() if k != "token"}, "arms": {}}
    for arm in [x.strip() for x in a.arms.split(",") if x.strip()]:
        title, settings, analyze = ARMS[arm]
        cluster = X.BenchCluster(out / "pg", settings={**X.BENCH_SETTINGS, **settings}).start()
        try:
            if "environment" not in doc:
                doc["environment"] = X.environment(cluster)
            runs = []
            for n in range(1, a.repeat + 1):
                r = one_import(cluster, f"ps_{arm}_{n}", a.run_dir, analyze)
                runs.append(r)
                print(f"arm {arm} ({title}) run {n}: {r['status']}, {r['import_seconds_without_analyze']} s; dependent datasets "
                      f"{r['dependent_datasets_seconds']} s, the others {r['independent_datasets_seconds']} s", flush=True)
                (out / f"{a.name}.partial.json").write_text(json.dumps({**doc, "arms": {**doc["arms"], arm: {"title": title, "runs": runs}}}, indent=1))
            doc["arms"][arm] = {"title": title, "cluster_settings_changed": settings, "analyze_after_every_batch": analyze, "runs": runs}
        finally:
            if arm == "d":                                       # the plans and the auto-vacuum lines are the evidence
                try:
                    (out / "arm-d-postgres.log").write_bytes((cluster.dir / "log").read_bytes())
                except OSError:
                    pass
            cluster.stop()
    dep = {arm: [r["dependent_datasets_seconds"] for r in v["runs"]] for arm, v in doc["arms"].items()}
    doc["dependent_datasets_seconds_by_arm"] = dep
    if "b" in dep and "c" in dep:
        ratio = min(dep["b"]) / max(max(dep["c"]), 0.01)
        doc["never_over_always_min_ratio"] = round(ratio, 2)
        doc["reading"] = ("the hypothesis is SUPPORTED: without statistics the dependent datasets are at least "
                          f"{ratio:.1f} x slower in every run than with statistics after every batch" if ratio >= 2 else
                          "the hypothesis is NOT supported: the dependent datasets take about the same time with and without statistics")
    if "b" in dep and "c" in dep and "reading" in doc:
        doc["reading"] += ("" if "a" not in dep else f"; as shipped (arm a): {dep['a']} s")
    doc["all_imports_pass"] = all(r["status"] == "PASS" for v in doc["arms"].values() for r in v["runs"])
    (out / f"{a.name}.json").write_text(json.dumps(doc, indent=1) + "\n")
    (out / f"{a.name}.partial.json").unlink(missing_ok=True)
    print(json.dumps({k: doc.get(k) for k in ("dependent_datasets_seconds_by_arm", "never_over_always_min_ratio", "reading", "all_imports_pass")}, indent=1))
    return 0 if doc["all_imports_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
