"""M5.2 WS1.b — like-for-like comparison of the identity operations between two revisions.

    PY=.ci-work/venvs/twin/bin/python
    $PY dev/m5/identity_ops_compare.py --out .ci-work/m5-2/ws1b/evidence/performance \
        [--baseline 00525e129891497f67146f86ddf0bd493ef26083] [--runs 5] [--buildings 2000]

WHAT IS HELD EQUAL
  * The measuring program: THIS checkout's dev/m5/identity_ops_benchmark.py is copied over the baseline's, so both
    revisions are driven by byte-identical measurement code (its SHA-256 is recorded). Only the code under
    measurement differs: the baseline is `git archive <rev>` unpacked into a scratch directory, never a checkout
    of the repository, so nothing is staged, checked out or committed.
  * The workload: the same deterministic synthetic inventory, the same parameters, the same request mix (seeded).
  * The runtime: the same interpreter and virtual environment, the same PostgreSQL binaries and settings, a fresh
    disposable cluster for every run, the same machine.
  * The schedule: runs alternate (baseline, candidate, candidate, baseline, …) so slow drift of a shared host falls
    on both sides.

WHAT THE RESULT IS
  For every metric: the per-run values of both revisions, their median and range, and the relative difference of
  the medians. A difference is reported as a difference only when the two ranges do not overlap; otherwise it is
  "within run-to-run variation". DEV class, synthetic, bounded: a comparison of two revisions on one machine, not an
  acceptance measurement of either.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import statistics
import subprocess  # nosec B404: runs git archive and this checkout's own benchmark with fixed argument vectors
import sys
import tarfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).resolve().parent / "identity_ops_benchmark.py"

# (label, path into the benchmark document, "higher" | "lower" is better)
METRICS = [
    ("registration: candidates/s", ("registration", "candidates_per_second"), "higher"),
    ("registration replay: candidates/s", ("registration", "replay", "candidates_per_second"), "higher"),
    ("reconciliation: candidates/s", ("reconciliation", "candidates_per_second"), "higher"),
    ("matching run: pairs evaluated/s", ("matching", "run", "pairs_evaluated_per_second"), "higher"),
    ("matching: feature evaluation µs/pair", ("matching", "feature_evaluation", "microseconds_per_pair"), "lower"),
    ("matching: pair generation s", ("matching", "candidate_pair_generation", "seconds"), "lower"),
    ("decision end to end (API, different): p50 ms", ("decision_end_to_end", "p50_ms"), "lower"),
    ("decision end to end (API, different): p95 ms", ("decision_end_to_end", "p95_ms"), "lower"),
    ("mixed spatial load: p50 ms", ("api_mixed_load", "p50_ms"), "lower"),
    ("mixed spatial load: p95 ms", ("api_mixed_load", "p95_ms"), "lower"),
    ("mixed spatial load: requests/s", ("api_mixed_load", "requests_per_second"), "higher"),
]
for _o in ("same", "not_a_building", "different"):
    METRICS += [(f"adjudication worker ({_o}) apply: p50 ms", ("adjudication_worker", "outcomes", _o, "apply", "p50_ms"), "lower"),
                (f"adjudication worker ({_o}) apply: p95 ms", ("adjudication_worker", "outcomes", _o, "apply", "p95_ms"), "lower")]
for _k in ("register_building_part", "register_dwelling", "register_parcel", "link_parcel_building", "read_children_public",
           "read_children_with_restricted", "read_parents"):
    METRICS += [(f"hierarchy {_k}: p50 ms", ("hierarchy", _k, "p50_ms"), "lower"),
                (f"hierarchy {_k}: p95 ms", ("hierarchy", _k, "p95_ms"), "lower")]


def dig(doc, path):
    for k in path:
        if not isinstance(doc, dict) or k not in doc:
            return None
        doc = doc[k]
    return doc


def export(rev: str, dest: Path) -> Path:
    """`git archive rev` unpacked as dest/PE (importable as the package PE), with this checkout's harness."""
    tree = dest / "PE"
    if tree.exists():
        shutil.rmtree(tree)
    tree.mkdir(parents=True)
    tar = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", rev], capture_output=True, check=True)  # nosec B603 B607
    with tarfile.open(fileobj=io.BytesIO(tar.stdout)) as tf:
        tf.extractall(tree)  # nosec B202: this repository's own tree at a named commit
    shutil.copyfile(HARNESS, tree / "dev" / "m5" / "identity_ops_benchmark.py")
    return tree


def one_run(tree: Path, alias: Path, out: Path, work: Path, a) -> tuple[dict | None, float, int]:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH",)}
    env["PYTHONPATH"] = str(alias)
    cmd = [sys.executable, str(tree / "dev" / "m5" / "identity_ops_benchmark.py"), "--out", str(out), "--buildings", str(a.buildings),
           "--warmup", str(a.warmup), "--samples", str(a.samples), "--clients", str(a.clients), "--decisions", str(a.decisions),
           "--hierarchy", str(a.hierarchy), "--work", str(work)]
    t0 = time.perf_counter()
    with open(out.parent / (out.name + ".log"), "w") as log:
        rc = subprocess.run(cmd, env=env, cwd=str(tree), stdout=log, stderr=subprocess.STDOUT).returncode  # nosec B603
    wall = time.perf_counter() - t0
    f = out / "identity-ops-benchmark.json"
    doc = json.loads(f.read_text()) if rc == 0 and f.exists() else None
    shutil.rmtree(work, ignore_errors=True)                         # the disposable cluster and the synthetic inputs
    return doc, wall, rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--baseline", default="00525e129891497f67146f86ddf0bd493ef26083")
    ap.add_argument("--scratch", type=Path, default=None, help="where the baseline tree is unpacked (default: <out>/trees)")
    ap.add_argument("--work-root", type=Path, default=Path.home() / ".cache" / "pe-m5-2-ws1b-bench",
                    help="where each run's disposable cluster lives; SHORT (a Unix socket path is at most 107 bytes) and outside "
                         "the repository; removed after each run")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--buildings", type=int, default=2000)
    ap.add_argument("--warmup", type=int, default=30)
    ap.add_argument("--samples", type=int, default=300)
    ap.add_argument("--clients", type=int, default=4)
    ap.add_argument("--decisions", type=int, default=30)
    ap.add_argument("--hierarchy", type=int, default=100)
    a = ap.parse_args()
    out = a.out.expanduser().resolve()
    ignored = REPO / ".ci-work"
    if (REPO == out or REPO in out.parents) and ignored not in out.parents:
        raise SystemExit(f"{out} is inside the repository: write under {ignored} or outside it")
    out.mkdir(parents=True, exist_ok=True)
    scratch = (a.scratch or out / "trees").expanduser().resolve()
    rev = subprocess.run(["git", "-C", str(REPO), "rev-parse", a.baseline + "^{commit}"], capture_output=True, text=True,  # nosec B603 B607
                         check=True).stdout.strip()
    base_tree = export(rev, scratch / "baseline")
    cand_alias = scratch / "candidate"
    cand_alias.mkdir(parents=True, exist_ok=True)
    link = cand_alias / "PE"
    if link.is_symlink():
        link.unlink()
    link.symlink_to(REPO)
    git = lambda *x: subprocess.run(["git", "-C", str(REPO), *x], capture_output=True, text=True).stdout  # noqa: E731  # nosec B603 B607
    sides = {"baseline": {"tree": base_tree, "alias": scratch / "baseline", "revision": rev, "runs": []},
             "candidate": {"tree": REPO, "alias": cand_alias, "revision": git("rev-parse", "HEAD").strip() + " + working tree",
                           "working_tree_diff_sha256": hashlib.sha256(git("diff", "HEAD").encode()).hexdigest(),
                           "changed_files": git("status", "--porcelain").splitlines(), "runs": []}}
    order = []
    for i in range(a.runs):
        order += ["baseline", "candidate"] if i % 2 == 0 else ["candidate", "baseline"]
    failures = []
    for n, side in enumerate(order):
        k = len(sides[side]["runs"]) + 1
        (out / f"{side}-run{k}").mkdir(parents=True, exist_ok=True)
        doc, wall, rc = one_run(sides[side]["tree"], sides[side]["alias"], out / f"{side}-run{k}",
                                a.work_root.expanduser().resolve() / f"{side[0]}{k}", a)
        print(f"[{n + 1}/{len(order)}] {side} run {k}: exit {rc}, {wall:.0f} s", flush=True)
        if doc is None:
            failures.append(f"{side} run {k}: exit {rc} (see {side}-run{k}.log)")
            sides[side]["runs"].append(None)
        else:
            sides[side]["runs"].append(doc)
    rows = []
    first = next((d for s in sides.values() for d in s["runs"] if d), {})
    # one row per API endpoint and percentile, and per query plan: a list in the document, addressed by its name
    metrics = list(METRICS)
    for e in first.get("api_latency_sequential", []):
        for pct in ("p50_ms", "p95_ms"):
            metrics.append((f"API {e['endpoint']}: {pct[:3]} ms", ("api_latency_sequential", e["endpoint"], pct), "lower"))
    for name in first.get("geometry_queries", {}):
        metrics.append((f"plan [{name}]: execution ms", ("geometry_queries", name, "execution_time_ms"), "lower"))

    def value(doc, path):
        if path[0] == "api_latency_sequential":
            return next((e.get(path[2]) for e in doc.get(path[0], []) if e["endpoint"] == path[1]), None)
        return dig(doc, path)
    for label, path, better in metrics:
        vals = {s: [v for v in (value(d, path) for d in sides[s]["runs"] if d) if isinstance(v, (int, float))] for s in sides}
        row = {"metric": label, "better": better}
        for s, v in vals.items():
            row[s] = None if not v else {"runs": v, "median": round(statistics.median(v), 3), "min": min(v), "max": max(v)}
        b, c = row["baseline"], row["candidate"]
        if b and c and b["median"]:
            row["change_of_median_percent"] = round((c["median"] - b["median"]) / b["median"] * 100, 1)
            overlap = not (c["min"] > b["max"] or c["max"] < b["min"])
            worse = (c["median"] > b["median"]) == (better == "lower")
            row["verdict"] = "within run-to-run variation" if overlap else ("REGRESSION" if worse else "improvement")
        else:
            row["verdict"] = "NOT COMPARABLE (missing on one side)"
        rows.append(row)
    summary = {
        "what": "M5.2 WS1.b identity operations: candidate working tree against the WS1.a baseline, same harness and workload",
        "label": "DEV · SYNTHETIC · BOUNDED — a comparison of two revisions on one shared machine",
        "harness_sha256": hashlib.sha256(HARNESS.read_bytes()).hexdigest(),
        "parameters": {k: getattr(a, k) for k in ("runs", "buildings", "warmup", "samples", "clients", "decisions", "hierarchy")},
        "schedule": order, "environment": first.get("environment"), "workload": first.get("workload"),
        "sides": {s: {k: v for k, v in d.items() if k not in ("tree", "alias", "runs")} | {"completed_runs": sum(1 for r in d["runs"] if r)}
                  for s, d in sides.items()},
        "comparison": rows, "failures": failures,
        "status": "COMPARED" if not failures and all(sum(1 for r in d["runs"] if r) == a.runs for d in sides.values()) else "INCOMPLETE"}
    (out / "comparison.json").write_text(json.dumps(summary, indent=1, default=str))
    md = ["| metric | baseline median (min … max) | candidate median (min … max) | Δ median | verdict |", "|---|---|---|---:|---|"]
    for r in rows:
        f = lambda x: "—" if not x else f"{x['median']} ({x['min']} … {x['max']})"  # noqa: E731
        md.append(f"| {r['metric']} | {f(r['baseline'])} | {f(r['candidate'])} | {r.get('change_of_median_percent', '—')} % | {r['verdict']} |")
    (out / "comparison.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    print(summary["status"], failures)
    return 0 if summary["status"] == "COMPARED" else 1


if __name__ == "__main__":
    sys.exit(main())
