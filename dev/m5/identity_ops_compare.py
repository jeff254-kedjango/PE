"""M5.2 WS1.b — like-for-like comparison of the identity operations between revisions.

    PY=.ci-work/venvs/twin/bin/python
    ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS
    $PY dev/m5/identity_ops_compare.py --out .ci-work/m5-2/ws1b-closure/evidence/performance \
        [--revision ws1a=00525e129891497f67146f86ddf0bd493ef26083] [--revision ws1b=cc001a77d71ad1dbef80e5a9f33a3bdd1c37e9a5] \
        [--warmup-runs 2] [--runs 5] [--buildings 1500]

SIDES
  Every `--revision LABEL=COMMIT` (default: the WS1.a commit and the committed WS1.b commit) and `candidate`, the
  working tree this script belongs to.

WHAT IS HELD EQUAL
  * The measuring program: THIS checkout's dev/m5/identity_ops_benchmark.py is copied over each revision's, so every
    side is driven by byte-identical measurement code (its SHA-256 is recorded). Only the code under measurement
    differs: a revision is a separate clone in a scratch directory, detached at the commit (it borrows this
    repository's objects read-only) — never a checkout of THIS repository, so nothing here is staged, checked out or
    committed.
  * The workload: the same deterministic synthetic inventory, the same parameters, the same seeded request mix.
  * The runtime: the same interpreter and virtual environment, the same PostgreSQL binaries and settings, a fresh
    disposable cluster for every run, the same machine.
  * The schedule: warm-up rounds first (every side once per round; discarded), then measured rounds in which the
    order of the sides rotates, so drift of a shared host falls on every side alike.

THAT EACH SIDE REALLY IS ITS REVISION
  A run reports, from inside the measuring process, the directory the package was imported from, the files its
  modules were loaded from and the SHA-256 of every source file of the identity code, the API, the migrations and the
  role model there (`code_identity`). This driver compares those hashes with `git show <commit>:<file>` (for the
  candidate: with the working tree, hashed before and after the whole comparison) and the file LIST with
  `git ls-tree`. A run whose code is not exactly its revision is not counted, and the comparison is INCOMPLETE.

WHAT THE RESULT IS
  For every metric and side: the per-run values, their median and range. For each pair of sides the relative
  difference of the medians, called a difference only when the two ranges do not overlap — otherwise "within
  run-to-run variation". DEV class, synthetic, bounded: a comparison of revisions on one machine, not an acceptance
  measurement of any of them.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess  # nosec B404  # runs git and this checkout's own benchmark with fixed argument vectors
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).resolve().parent / "identity_ops_benchmark.py"
IDENTITY_GLOBS = ("twin/identity/*.py", "twin/api/*.py", "twin/migrations/*.sql", "twin/*.py", "ops/db/privileges.py")
DEFAULT_REVISIONS = ("ws1a=00525e129891497f67146f86ddf0bd493ef26083", "ws1b=cc001a77d71ad1dbef80e5a9f33a3bdd1c37e9a5")

# (label, path into the benchmark document, "higher" | "lower" is better)
METRICS = [
    ("registration: candidates/s", ("registration", "candidates_per_second"), "higher"),
    ("registration replay: candidates/s", ("registration", "replay", "candidates_per_second"), "higher"),
    ("reconciliation: candidates/s", ("reconciliation", "candidates_per_second"), "higher"),
    ("matching run: pairs evaluated/s", ("matching", "run", "pairs_evaluated_per_second"), "higher"),
    ("matching run: seconds", ("matching", "run", "seconds"), "lower"),
    ("matching: feature evaluation µs/pair", ("matching", "feature_evaluation", "microseconds_per_pair"), "lower"),
    ("matching: pair generation s", ("matching", "candidate_pair_generation", "seconds"), "lower"),
    ("decision end to end (API, different): p50 ms", ("decision_end_to_end", "p50_ms"), "lower"),
    ("decision end to end (API, different): p95 ms", ("decision_end_to_end", "p95_ms"), "lower"),
    ("mixed spatial load: p50 ms", ("api_mixed_load", "p50_ms"), "lower"),
    ("mixed spatial load: p95 ms", ("api_mixed_load", "p95_ms"), "lower"),
    ("mixed spatial load: requests/s", ("api_mixed_load", "requests_per_second"), "higher"),
]
for _o in ("same", "not_a_building", "different"):
    METRICS += [(f"adjudication worker ({_o}) submit: p50 ms", ("adjudication_worker", "outcomes", _o, "submit", "p50_ms"), "lower"),
                (f"adjudication worker ({_o}) apply: p50 ms", ("adjudication_worker", "outcomes", _o, "apply", "p50_ms"), "lower"),
                (f"adjudication worker ({_o}) apply: p95 ms", ("adjudication_worker", "outcomes", _o, "apply", "p95_ms"), "lower")]
for _k in ("register_building_part", "register_dwelling", "register_parcel", "link_parcel_building", "read_children_public",
           "read_children_with_restricted", "read_parents"):
    METRICS += [(f"hierarchy {_k}: p50 ms", ("hierarchy", _k, "p50_ms"), "lower"),
                (f"hierarchy {_k}: p95 ms", ("hierarchy", _k, "p95_ms"), "lower")]


_COMMIT_ID = re.compile(r"[0-9a-f]{40}\Z")


def git(*a: str, binary: bool = False):
    r = subprocess.run(["git", "-C", str(REPO), *a], capture_output=True)   # nosec B603, B607  # git from PATH, argument vector, no shell
    return r.stdout if binary else r.stdout.decode()


def dig(doc, path):
    for k in path:
        if not isinstance(doc, dict) or k not in doc:
            return None
        doc = doc[k]
    return doc


def export(rev: str, dest: Path) -> Path:
    """A revision as dest/PE (importable as the package PE): a SEPARATE clone that borrows this repository's objects
    read-only (`git clone --shared --no-checkout`), detached at the commit — the benchmark's own environment record
    asks git which commit it is in, so the tree must be a repository whose HEAD is that commit. Nothing is checked
    out, staged or written in THIS repository. This checkout's harness is then copied over the revision's."""
    if not _COMMIT_ID.fullmatch(rev):
        # `rev` becomes a git argument: only a full commit id is one (never a name that could be read as an option)
        raise SystemExit(f"not a commit id: {rev!r}")
    tree = dest / "PE"
    if tree.exists():
        shutil.rmtree(tree)
    dest.mkdir(parents=True, exist_ok=True)
    for cmd in (["git", "clone", "--quiet", "--shared", "--no-checkout", str(REPO), str(tree)],
                ["git", "-C", str(tree), "checkout", "--quiet", "--detach", rev]):
        subprocess.run(cmd, check=True, capture_output=True)   # nosec B603, B607  # git from PATH, no shell; rev is a verified 40-hex commit id
    head = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()   # nosec B603, B607  # git from PATH, fixed vector, no shell
    if head != rev:
        raise SystemExit(f"the clone for {rev} is at {head}")
    shutil.copyfile(HARNESS, tree / "dev" / "m5" / "identity_ops_benchmark.py")
    return tree


def matches(path: str) -> bool:
    return any(fnmatch.fnmatchcase(path, g) and path.count("/") == g.count("/") for g in IDENTITY_GLOBS)


def expected_files(rev: str | None) -> dict:
    """path → SHA-256 of the identity source files of a commit (from git), or of the working tree (rev None)."""
    if rev is None:
        return {str(f.relative_to(REPO)): hashlib.sha256(f.read_bytes()).hexdigest() for g in IDENTITY_GLOBS for f in sorted(REPO.glob(g))}
    names = [n for n in git("ls-tree", "-r", "--name-only", rev, "--", "twin", "ops/db/privileges.py").splitlines() if matches(n)]
    return {n: hashlib.sha256(git("show", f"{rev}:{n}", binary=True)).hexdigest() for n in names}


def verify(doc: dict | None, want: dict, tree: Path) -> dict:
    """Does a run's own account of the code it loaded equal the revision's files?"""
    if doc is None or "code_identity" not in doc:
        return {"verified": False, "why": "the run reported no code identity"}
    ci = doc["code_identity"]
    got = ci["files"]
    differing = sorted(k for k in set(got) | set(want) if got.get(k) != want.get(k))
    ok = (not differing and Path(ci["package_root"]).resolve() == tree.resolve() and ci["all_modules_under_package_root"])
    return {"verified": ok, "files_compared": len(want), "differing_files": differing[:10], "package_root": ci["package_root"],
            "expected_package_root": str(tree.resolve()), "tree_sha256": ci["tree_sha256"],
            "schema_version_in_the_measured_database": ci.get("schema_version_in_the_measured_database"),
            "migrations": len(ci["migrations"]), "markers": ci["markers"]}


def one_run(tree: Path, alias: Path, out: Path, work: Path, a) -> tuple[dict | None, float, int]:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH",)}
    env["PYTHONPATH"] = str(alias)
    cmd = [sys.executable, str(tree / "dev" / "m5" / "identity_ops_benchmark.py"), "--out", str(out), "--buildings", str(a.buildings),
           "--warmup", str(a.warmup), "--samples", str(a.samples), "--clients", str(a.clients), "--decisions", str(a.decisions),
           "--hierarchy", str(a.hierarchy), "--work", str(work), "--concurrency", a.concurrency, "--per-client", str(a.per_client),
           "--decisions-per-caller", str(a.decisions_per_caller)]
    t0 = time.perf_counter()
    with open(out.parent / (out.name + ".log"), "w") as log:
        rc = subprocess.run(cmd, env=env, cwd=str(tree), stdout=log, stderr=subprocess.STDOUT).returncode  # nosec B603  # this interpreter running the benchmark; argparse-typed values, no shell
    wall = time.perf_counter() - t0
    f = out / "identity-ops-benchmark.json"
    doc = json.loads(f.read_text()) if rc == 0 and f.exists() else None
    shutil.rmtree(work, ignore_errors=True)                         # the disposable cluster and the synthetic inputs
    return doc, wall, rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--revision", action="append", default=None, metavar="LABEL=COMMIT",
                    help=f"a committed revision to compare (repeatable; default: {' '.join(DEFAULT_REVISIONS)})")
    ap.add_argument("--scratch", type=Path, default=None, help="where revisions are unpacked (default: <out>/trees)")
    ap.add_argument("--work-root", type=Path, default=Path.home() / ".cache" / "pe-m5-2-ws1b-bench",
                    help="where each run's disposable cluster lives; SHORT (a Unix socket path is at most 107 bytes) and outside "
                         "the repository; removed after each run")
    ap.add_argument("--warmup-runs", type=int, default=2, help="complete runs per side before measuring (discarded)")
    ap.add_argument("--runs", type=int, default=5, help="measured runs per side")
    ap.add_argument("--buildings", type=int, default=1500)
    ap.add_argument("--warmup", type=int, default=30, help="requests discarded before each API measurement inside a run")
    ap.add_argument("--samples", type=int, default=300)
    ap.add_argument("--clients", type=int, default=4)
    ap.add_argument("--decisions", type=int, default=30)
    ap.add_argument("--hierarchy", type=int, default=100)
    ap.add_argument("--concurrency", default="1,5,20")
    ap.add_argument("--per-client", type=int, default=40)
    ap.add_argument("--decisions-per-caller", type=int, default=3)
    a = ap.parse_args()
    out = a.out.expanduser().resolve()
    ignored = REPO / ".ci-work"
    if (REPO == out or REPO in out.parents) and ignored not in out.parents:
        raise SystemExit(f"{out} is inside the repository: write under {ignored} or outside it")
    out.mkdir(parents=True, exist_ok=True)
    scratch = (a.scratch or out / "trees").expanduser().resolve()
    sides: dict = {}
    for spec in (a.revision or DEFAULT_REVISIONS):
        label, _, commit = spec.partition("=")
        # --verify: exactly one object or nothing; --end-of-options: a COMMIT that starts with '-' is not an option
        rev = git("rev-parse", "--verify", "--quiet", "--end-of-options", commit + "^{commit}").strip()
        if not _COMMIT_ID.fullmatch(rev):
            raise SystemExit(f"--revision {label}: {commit!r} does not name a commit of this repository")
        if not label or not rev or label == "candidate":
            raise SystemExit(f"--revision {spec!r}: LABEL=COMMIT with a commit of this repository")
        sides[label] = {"tree": export(rev, scratch / label), "alias": scratch / label, "revision": rev, "expected": expected_files(rev)}
    cand_alias = scratch / "candidate"
    cand_alias.mkdir(parents=True, exist_ok=True)
    link = cand_alias / "PE"
    if link.is_symlink():
        link.unlink()
    link.symlink_to(REPO)
    sides["candidate"] = {"tree": REPO, "alias": cand_alias, "revision": git("rev-parse", "HEAD").strip() + " + working tree",
                          "expected": expected_files(None), "working_tree_diff_sha256": hashlib.sha256(git("diff", "HEAD").encode()).hexdigest(),
                          "changed_files": git("status", "--porcelain").splitlines()}
    for s in sides.values():
        s["runs"], s["warmups"], s["verifications"] = [], [], []
    labels = list(sides)
    # the revisions must actually differ, or the comparison compares nothing
    trees = {k: hashlib.sha256("".join(f"{p} {h}\n" for p, h in sorted(s["expected"].items())).encode()).hexdigest() for k, s in sides.items()}
    order = []
    for i in range(a.warmup_runs):
        order += [(s, "warmup") for s in labels]
    for i in range(a.runs):
        k = i % len(labels)
        order += [(s, "measured") for s in labels[k:] + labels[:k]]          # the order rotates from round to round
    failures = []
    for n, (side, kind) in enumerate(order):
        s = sides[side]
        k = len(s["runs"] if kind == "measured" else s["warmups"]) + 1
        name = f"{side}-{'run' if kind == 'measured' else 'warmup'}{k}"
        (out / name).mkdir(parents=True, exist_ok=True)
        doc, wall, rc = one_run(s["tree"], s["alias"], out / name, a.work_root.expanduser().resolve() / f"{side[:5]}{n}", a)
        v = verify(doc, s["expected"], Path(s["tree"]))
        print(f"[{n + 1}/{len(order)}] {name}: exit {rc}, {wall:.0f} s, code verified: {v['verified']}", flush=True)
        if doc is None or not v["verified"]:
            failures.append(f"{name}: exit {rc}; code verified: {v['verified']} {v.get('differing_files') or v.get('why') or ''}")
            doc = None
        if kind == "measured":
            s["runs"].append(doc)
            s["verifications"].append({"run": name, **v})
        else:
            s["warmups"].append({"run": name, "completed": doc is not None, "seconds": round(wall)})
    if expected_files(None) != sides["candidate"]["expected"]:
        failures.append("the working tree changed while the comparison ran: the candidate's runs do not describe one revision")
    first = next((d for s in sides.values() for d in s["runs"] if d), {})
    metrics = list(METRICS)
    for e in first.get("api_latency_sequential", []):
        for pct in ("p50_ms", "p95_ms"):
            metrics.append((f"API {e['endpoint']}: {pct[:3]} ms", ("api_latency_sequential", e["endpoint"], pct), "lower"))
    for name in first.get("geometry_queries", {}):
        metrics.append((f"plan [{name}]: execution ms", ("geometry_queries", name, "execution_time_ms"), "lower"))
    # the concurrency sweep: per workload and caller count, latency percentiles, throughput, errors, CPU, memory, PostgreSQL
    for e in (first.get("concurrency_sweep") or {}).get("results", []):
        key = (e["workload"], e["clients"])
        for field, better in (("throughput_rps", "higher"), ("p50_ms", "lower"), ("p95_ms", "lower"), ("p99_ms", "lower"),
                              ("error_rate", "lower")):
            metrics.append((f"{e['workload']} × {e['clients']}: {field}", ("concurrency_sweep", key, field), better))
        for proc in ("twin_api", "postgres", "adjudication_worker"):
            metrics.append((f"{e['workload']} × {e['clients']}: CPU % {proc}", ("concurrency_sweep", key, ("cpu", proc)), "lower"))
            metrics.append((f"{e['workload']} × {e['clients']}: peak RSS MB {proc}", ("concurrency_sweep", key, ("rss", proc)), "lower"))
        for pg in ("max_backends_waiting_for_a_lock", "samples_with_a_lock_wait", "blks_read", "buffer_hit_ratio", "temp_bytes"):
            metrics.append((f"{e['workload']} × {e['clients']}: postgres {pg}", ("concurrency_sweep", key, ("pg", pg)),
                            "higher" if pg == "buffer_hit_ratio" else "lower"))
    for e in (first.get("decision_concurrency") or {}).get("results", []):
        if "requests" not in e:
            continue
        for field, better in (("throughput_rps", "higher"), ("p50_ms", "lower"), ("p95_ms", "lower"), ("p99_ms", "lower"),
                              ("error_rate", "lower"), ("decisions_applied", "higher")):
            metrics.append((f"decisions (API, different) × {e['clients']}: {field}", ("decision_concurrency", e["clients"], field), better))
        for proc in ("twin_api", "postgres", "adjudication_worker"):
            metrics.append((f"decisions × {e['clients']}: CPU % {proc}", ("decision_concurrency", e["clients"], ("cpu", proc)), "lower"))
        metrics.append((f"decisions × {e['clients']}: postgres max lock waiters", ("decision_concurrency", e["clients"],
                                                                                  ("pg", "max_backends_waiting_for_a_lock")), "lower"))
    for st in (first.get("resource_stages") or {}):
        for g in (first["resource_stages"][st]["processes"]):
            metrics.append((f"stage {st}: CPU s {g}", ("resource_stages", st, ("cpu_s", g)), "lower"))
            metrics.append((f"stage {st}: peak RSS MB {g}", ("resource_stages", st, ("rss", g)), "lower"))
        for pg in ("blks_read", "tup_inserted", "temp_bytes", "max_backends_waiting_for_a_lock"):
            metrics.append((f"stage {st}: postgres {pg}", ("resource_stages", st, ("pg", pg)), "lower"))

    def resource(entry, sub):
        if not isinstance(sub, tuple):
            return entry.get(sub)
        res = entry.get("resources", entry)
        kind, name = sub
        if kind == "pg":
            return res["postgres"].get(name)
        procs = res["processes"]
        hit = next((v for k, v in procs.items() if k == name or k.startswith(name)), None)
        if hit is None:
            return None
        return {"cpu": hit["cpu_utilisation_percent"], "cpu_s": hit["cpu_seconds"], "rss": hit["peak_rss_mb"]}[kind]

    def value(doc, path):
        if path[0] == "api_latency_sequential":
            return next((e.get(path[2]) for e in doc.get(path[0], []) if e["endpoint"] == path[1]), None)
        if path[0] == "concurrency_sweep":
            e = next((e for e in (doc.get(path[0]) or {}).get("results", []) if (e["workload"], e["clients"]) == path[1]), None)
            return None if e is None else resource(e, path[2])
        if path[0] == "decision_concurrency":
            e = next((e for e in (doc.get(path[0]) or {}).get("results", []) if e.get("clients") == path[1] and "requests" in e), None)
            return None if e is None else resource(e, path[2])
        if path[0] == "resource_stages":
            e = (doc.get(path[0]) or {}).get(path[1])
            return None if e is None else resource(e, path[2])
        return dig(doc, path)
    pairs = [(x, y) for i, x in enumerate(labels) for y in labels[i + 1:]]
    rows = []
    for label, path, better in metrics:
        row = {"metric": label, "better": better, "sides": {}, "comparisons": {}}
        for s in labels:
            v = [x for x in (value(d, path) for d in sides[s]["runs"] if d) if isinstance(x, (int, float))]
            row["sides"][s] = None if not v else {"runs": v, "median": round(statistics.median(v), 3), "min": min(v), "max": max(v),
                                                  "spread_percent_of_median": round((max(v) - min(v)) / statistics.median(v) * 100, 1)
                                                  if statistics.median(v) else None}
        for x, y in pairs:
            b, c = row["sides"][x], row["sides"][y]
            if b and c and b["median"]:
                overlap = not (c["min"] > b["max"] or c["max"] < b["min"])
                worse = (c["median"] > b["median"]) == (better == "lower")
                row["comparisons"][f"{x} -> {y}"] = {
                    "change_of_median_percent": round((c["median"] - b["median"]) / b["median"] * 100, 1),
                    "verdict": "within run-to-run variation" if overlap else ("REGRESSION" if worse else "improvement")}
            else:
                row["comparisons"][f"{x} -> {y}"] = {"change_of_median_percent": None, "verdict": "NOT COMPARABLE (missing on one side)"}
            # paired: round k of x against round k of y (measured back to back, order alternating between rounds)
            px = [value(d, path) if d else None for d in sides[x]["runs"]]
            py = [value(d, path) if d else None for d in sides[y]["runs"]]
            ratios = [round((v2 - v1) / v1 * 100, 1) for v1, v2 in zip(px, py)
                      if isinstance(v1, (int, float)) and isinstance(v2, (int, float)) and v1]
            if ratios:
                worse = [r for r in ratios if (r > 0) == (better == "lower") and r != 0]
                row["comparisons"][f"{x} -> {y}"]["paired_change_percent"] = ratios
                row["comparisons"][f"{x} -> {y}"]["paired_median_change_percent"] = round(statistics.median(ratios), 1)
                row["comparisons"][f"{x} -> {y}"]["pairs_worse"] = f"{len(worse)}/{len(ratios)}"
        rows.append(row)
    complete = not failures and all(sum(1 for r in s["runs"] if r) == a.runs for s in sides.values())
    summary = {
        "what": "M5.2 WS1.b identity operations: revisions compared on the same harness and workload",
        "label": "DEV · SYNTHETIC · BOUNDED — a comparison of revisions on one shared machine",
        "harness_sha256": hashlib.sha256(HARNESS.read_bytes()).hexdigest(),
        "parameters": {k: getattr(a, k) for k in ("warmup_runs", "runs", "buildings", "warmup", "samples", "clients", "decisions", "hierarchy",
                                                  "concurrency", "per_client", "decisions_per_caller")},
        "method": {"warm_up": f"{a.warmup_runs} complete run(s) per side, discarded; inside each run {a.warmup} requests discarded per API endpoint",
                   "repetitions": f"{a.runs} measured runs per side, each on a new disposable cluster",
                   "statistics": "per metric: median and range over the runs; a run's own p50 / p95 are nearest-rank percentiles of its samples",
                   "schedule": [f"{s}:{k}" for s, k in order]},
        "environment": first.get("environment"), "workload": first.get("workload"),
        "sides": {k: {"revision": s["revision"], "identity_tree_sha256": trees[k], "completed_runs": sum(1 for r in s["runs"] if r),
                      "warmups": s["warmups"], "verifications": s["verifications"],
                      **({"working_tree_diff_sha256": s["working_tree_diff_sha256"], "changed_files": s["changed_files"]} if k == "candidate" else {})}
                  for k, s in sides.items()},
        "revisions_differ": {f"{x} vs {y}": trees[x] != trees[y] for x, y in pairs},
        "comparison": rows, "failures": failures, "status": "COMPARED" if complete else "INCOMPLETE"}
    (out / "comparison.json").write_text(json.dumps(summary, indent=1, default=str))
    f = lambda x: "—" if not x else f"{x['median']} ({x['min']} … {x['max']})"  # noqa: E731
    md = ["| metric (better) | " + " | ".join(f"{s} median (min … max)" for s in labels) + " | "
          + " | ".join(f"Δ {x} → {y}" for x, y in pairs) + " |", "|---|" + "---|" * len(labels) + "---|" * len(pairs)]
    for r in rows:
        cmp_ = [r["comparisons"][f"{x} -> {y}"] for x, y in pairs]
        md.append(f"| {r['metric']} ({r['better']}) | " + " | ".join(f(r["sides"][s]) for s in labels) + " | "
                  + " | ".join(f"{c['change_of_median_percent']} % (paired median {c.get('paired_median_change_percent', '—')} %, "
                               f"worse in {c.get('pairs_worse', '—')}) — {c['verdict']}" for c in cmp_) + " |")
    (out / "comparison.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    print(summary["status"], failures)
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
