"""M5.1b import performance against a baseline commit: the SAME run directory, the SAME cluster and settings, the
same procedure, measured alternately.

    PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=<directory in which this checkout is importable as PE>
    $PY dev/m5/compare_import.py --run-dir SAMPLE_DIR --baseline-rev e56e2e9 --out .ci-work/m5-1b/evidence

  baseline   the tree of --baseline-rev, extracted read-only from Git (`git archive`) into WORK/baseline/PE
  candidate  this working tree
  procedure  one disposable cluster (durable settings: fsync on, …); one unmeasured warm-up import; then
             --repetitions rounds, each round one import per tree into a fresh database, the order alternating
             from round to round (b c, c b, b c, …) so that drift of a shared machine falls on both alike;
             each database is dropped after its measurement (one sample database on disk at a time)
  measured   end-to-end wall time and rows/s, the importer's own time per phase, the importer process's peak RSS,
             WAL written, database growth, temporary files — per run; median and range per tree
  budget     PROPOSED (assignment §8.1): the candidate's median throughput not more than 10 % below the baseline's
             and its median peak RSS not more than 10 % above. If the spread of the baseline's own runs exceeds
             the budget, the comparison cannot support a verdict and is reported NOT VERIFIED.

A single run proves nothing: no improvement is claimed from this script, only whether the budget holds.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as X  # noqa: E402

BUDGET = 0.10
ONE = Path(__file__).resolve().parent / "_import_once.py"


def spread(values: list[float]) -> dict:
    return {"median": statistics.median(values), "min": min(values), "max": max(values),
            "range_over_median": (max(values) - min(values)) / statistics.median(values) if statistics.median(values) else None,
            "values": values}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--baseline-rev", required=True)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--work", type=Path, default=None)
    ap.add_argument("--repetitions", type=int, default=3)
    ap.add_argument("--no-warmup", action="store_true")
    a = ap.parse_args()
    out = X.guard_out(a.out)
    work = X.guard_out(a.work or out / "compare-work")
    X.require_free(work, 12 * 1024 ** 3, "import comparison")
    rev = subprocess.run(["git", "-C", str(X.REPO), "rev-parse", a.baseline_rev], check=True, capture_output=True, text=True).stdout.strip()
    base = work / f"baseline-{rev[:12]}"
    if not (base / "PE" / "twin").is_dir():
        (base / "PE").mkdir(parents=True)
        tar = subprocess.run(["git", "-C", str(X.REPO), "archive", rev], check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", str(base / "PE")], input=tar, check=True)
    alias = Path(tempfile.mkdtemp(prefix="pe-alias-"))
    os.symlink(X.REPO, alias / "PE", target_is_directory=True)
    trees = {"baseline": base, "candidate": alias}
    cluster = X.BenchCluster(work / "pg").start()
    runs: dict = {"baseline": [], "candidate": []}
    try:
        env_doc = X.environment(cluster)

        def once(tree: str, name: str, label: str) -> dict:
            target = out / f"compare-{label}.json"
            env = {**os.environ, "PYTHONPATH": str(trees[tree])}
            # the very same command for both trees; only PYTHONPATH (which tree is PE) differs
            subprocess.run([sys.executable, str(ONE), "--cluster-dir", str(cluster.dir), "--port", str(cluster.port), "--database", name,
                            "--run-dir", str(a.run_dir), "--out", str(target), "--label", label], env=env, check=False)
            return json.loads(target.read_text())
        warm = None if a.no_warmup else once("candidate", "warmup", "warmup")
        for rep in range(1, a.repetitions + 1):
            for tree in (("baseline", "candidate") if rep % 2 else ("candidate", "baseline")):
                r = once(tree, f"{tree}_{rep}", f"{tree}-{rep}")
                runs[tree].append(r)
                print(f"round {rep} {tree}: {r.get('wall_seconds')} s, {r.get('rows_per_second')} rows/s, RSS "
                      f"{r.get('importer_process_peak_rss_mb')} MB, WAL {r.get('wal_bytes', 0) / 1e9:.2f} GB", flush=True)
    finally:
        cluster.stop()
        os.unlink(alias / "PE")
        os.rmdir(alias)
    ok_runs = all(r["status"] == "PASS" for rs in runs.values() for r in rs)
    summary = {}
    for tree, rs in runs.items():
        summary[tree] = {"importer_version": rs[0]["importer_version"], "schema_version": rs[0]["schema_version"],
                         "rows": rs[0].get("rows"), "wall_seconds": spread([r["wall_seconds"] for r in rs]),
                         "rows_per_second": spread([r["rows_per_second"] for r in rs]),
                         "peak_rss_mb": spread([r["importer_process_peak_rss_mb"] for r in rs]),
                         "wal_gb": spread([round(r["wal_bytes"] / 1e9, 3) for r in rs]),
                         "database_growth_gb": spread([round(r["database_growth_bytes"] / 1e9, 3) for r in rs]),
                         "temp_bytes": [r["temp_bytes"] for r in rs], "temp_files": [r["temp_files"] for r in rs],
                         "phase_seconds_median": {k: statistics.median([r["importer_seconds"][k] for r in rs])
                                                  for k in rs[0]["importer_seconds"]}} if all(r["status"] == "PASS" for r in rs) else None
    verdict = {"budget": BUDGET, "budget_status": "PROPOSED — not an approved target"}
    if ok_runs and summary["baseline"] and summary["candidate"]:
        b, c = summary["baseline"], summary["candidate"]
        thr = c["rows_per_second"]["median"] / b["rows_per_second"]["median"] - 1
        rss = c["peak_rss_mb"]["median"] / b["peak_rss_mb"]["median"] - 1
        noise = b["rows_per_second"]["range_over_median"]
        verdict.update(median_throughput_change=round(thr, 4), median_peak_rss_change=round(rss, 4),
                       baseline_throughput_range_over_median=round(noise, 4))
        if thr >= -BUDGET and rss <= BUDGET:
            verdict["status"] = "PASS"
            verdict["reason"] = "the candidate's median throughput and peak RSS are within the 10 % budget of the baseline's"
        elif noise > BUDGET:
            verdict["status"] = "NOT VERIFIED"
            verdict["reason"] = (f"the baseline's own runs differ by {noise:.0%} of their median — more than the budget: this "
                                 "machine cannot resolve a 10 % difference in these runs")
        else:
            verdict["status"] = "FAIL"
            verdict["reason"] = "the candidate is outside the 10 % budget and the baseline's runs agree more closely than that"
    else:
        verdict.update(status="FAIL", reason="at least one import did not complete with reconciliation PASS")
    doc = {"what": "M5.1b evidence import against the M5.1a baseline: same input, cluster, settings and procedure, alternating order",
           "run_dir": str(a.run_dir), "baseline_rev": rev, "candidate": "working tree on " + env_doc["git_head"],
           "environment": env_doc, "repetitions": a.repetitions, "warmup": warm, "runs": runs, "summary": summary, "verdict": verdict}
    X.write_json(out / "import-comparison.json", doc)
    md = ["# Evidence import: M5.1b working tree against the M5.1a baseline", "",
          f"Verdict against the PROPOSED 10 % budget: **{verdict['status']}** — {verdict.get('reason')}", "",
          f"Input `{a.run_dir}`; baseline `{rev[:12]}`; {env_doc['cpu']}, {env_doc['logical_cpus']} logical CPUs, {env_doc['ram_gb']} GB; "
          f"PostgreSQL {env_doc.get('postgresql')}; {env_doc['utc']}.", "",
          "| Tree | Importer | Schema | Round | Wall s | Rows/s | Peak RSS MB | WAL GB | DB growth GB | Temp bytes | Load avg (1 min) before → after |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for tree, rs in runs.items():
        for i, r in enumerate(rs, 1):
            md.append(f"| {tree} | {r['importer_version']} | {r['schema_version']} | {i} | {r['wall_seconds']:.1f} | {r.get('rows_per_second', 0):,.0f} | "
                      f"{r['importer_process_peak_rss_mb']:.0f} | {r['wal_bytes'] / 1e9:.2f} | {r['database_growth_bytes'] / 1e9:.2f} | "
                      f"{r['temp_bytes']} | {r['load_average_before'][0]:.1f} → {r['load_average_after'][0]:.1f} |")
    for tree, s in summary.items():
        if s:
            md += ["", f"**{tree}** median (min–max): wall {s['wall_seconds']['median']:.1f} s ({s['wall_seconds']['min']:.1f}–{s['wall_seconds']['max']:.1f}); "
                   f"{s['rows_per_second']['median']:,.0f} rows/s ({s['rows_per_second']['min']:,.0f}–{s['rows_per_second']['max']:,.0f}); "
                   f"peak RSS {s['peak_rss_mb']['median']:.0f} MB ({s['peak_rss_mb']['min']:.0f}–{s['peak_rss_mb']['max']:.0f}); "
                   f"phases (median s): {json.dumps({k: round(v, 1) for k, v in s['phase_seconds_median'].items()})}"]
    (out / "import-comparison.md").write_text("\n".join(md) + "\n")
    print(json.dumps(verdict))
    return 0 if verdict["status"] != "FAIL" else 1


if __name__ == "__main__":
    sys.exit(main())
