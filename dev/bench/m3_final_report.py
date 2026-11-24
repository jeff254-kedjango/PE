"""Assembles the M3 FINAL acceptance evidence (machine-readable + human-readable) from actual run outputs only.

    python3 dev/bench/m3_final_report.py EVIDENCE_DIR PERF_SCRATCH_DIR

EVIDENCE_DIR (dev/bench/results/m3/final) must contain: acceptance.json (final validation), db-new-full.json (≥ 3
disposable databases, format-3 bundle), db-base-compat.json + db-new-compat.json (like-for-like format-2 bundle, the
38915db ingester vs this one), tests.json. PERF_SCRATCH_DIR holds the /usr/bin/time outputs of the alternating
baseline / new runs (run_final.sh) and of the first baseline capture. Writes perf-final.json,
m3-final-acceptance.json and m3-final-acceptance.md. Every performance target is evaluated individually; a target
whose comparison is not like-for-like is reported NOT_VERIFIED, never as an improvement.
"""
from __future__ import annotations

import hashlib
import json
import platform
import re
import statistics
import sys
from pathlib import Path


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load(p: Path):
    return json.loads(p.read_text()) if p.exists() else None


def timefile(p: Path) -> dict:
    s = p.read_text()
    e = re.search(r"Elapsed \(wall clock\) time \(h:mm:ss or m:ss\): (\S+)", s).group(1).split(":")
    sec = sum(float(x) * 60 ** i for i, x in enumerate(reversed(e)))
    return {"wall_s": round(sec, 2), "peak_rss_mib": round(int(re.search(r"Maximum resident set size \(kbytes\): (\d+)", s).group(1)) / 1024, 1)}


def summ(xs):
    ys = sorted(xs)
    return {"n": len(xs), "values": xs, "median": statistics.median(ys), "max": ys[-1], "min": ys[0]}


def perf(scratch: Path) -> dict:
    P = scratch / "final"
    out = {"method": "alternating runs (baseline 38915db code, then this code) on the same machine, same inputs, warm page cache, "
                     "sequentially (no concurrent benchmark); /usr/bin/time -v", "workloads": {}}
    for key, label in (("qa", "full real-data QA (validate)"), ("be", "processing-extents + catchments build"), ("bs", "slope generation")):
        w = {}
        for impl in ("base", "new"):
            runs = []
            for i in (1, 2, 3):
                t = P / f"{impl}-{key}{i}.time"
                if t.exists():
                    r = timefile(t)
                    envf = P / f"{impl}-{key}{i}.env"
                    r["env"] = load(envf) if envf.exists() else None
                    shaf = P / f"{impl}-{key}{i}.sha"
                    if shaf.exists():
                        r["output_sha256"] = shaf.read_text().split()
                    runs.append(r)
            w[impl] = {"runs": runs, "wall_s": summ([r["wall_s"] for r in runs]) if runs else None,
                       "peak_rss_mib": summ([r["peak_rss_mib"] for r in runs]) if runs else None}
        if key in ("be", "bs"):
            shas = {json.dumps(r.get("output_sha256")) for impl in ("base", "new") for r in w[impl]["runs"]}
            w["outputs_identical_base_vs_new_all_runs"] = len(shas) == 1
        out["workloads"][key] = {"label": label, **w}
    S = scratch / "slope"          # the slope comparison actually adopted: sequential counties (alternating with the baseline)
    if S.exists():
        rejected = out["workloads"].get("bs")
        w = {}
        for impl, tag in (("base", "base"), ("new", "seq")):
            runs = []
            for i in (1, 2, 3):
                t = S / f"{tag}-bs{i}.time"
                if t.exists():
                    r = timefile(t)
                    r["env"] = load(S / f"{tag}-bs{i}.env")
                    r["output_sha256"] = (S / f"{tag}-bs{i}.sha").read_text().split()
                    runs.append(r)
            w[impl] = {"runs": runs, "wall_s": summ([r["wall_s"] for r in runs]), "peak_rss_mib": summ([r["peak_rss_mib"] for r in runs])}
        shas = {json.dumps(r["output_sha256"]) for impl in ("base", "new") for r in w[impl]["runs"]}
        w["outputs_identical_base_vs_new_all_runs"] = len(shas) == 1
        out["workloads"]["bs"] = {"label": "slope generation (adopted: sequential counties, uncompressed intermediates)", **w,
                                  "rejected_variant_three_concurrent_counties": rejected}
    first = {}
    for key in ("qa", "be", "bs"):
        runs = [timefile(t) for t in sorted(scratch.glob(f"base-{key}[123].time"))]
        first[key] = {"runs": runs, "wall_s": summ([r["wall_s"] for r in runs]) if runs else None}
    out["baseline_first_capture"] = first
    return out


def target(name, baseline, current, op, comparable, why="", unit=""):
    if current is None or baseline is None:
        st = "NOT_VERIFIED"
    elif not comparable:
        st = "NOT_VERIFIED"
    else:
        st = "MET" if (current < baseline if op == "<" else current <= baseline) else "NOT_MET"
    return {"target": name, "baseline": baseline, "current": current, "condition": f"current {op} baseline", "unit": unit,
            "like_for_like": comparable, "status": st, "note": why,
            "delta": None if current is None or baseline is None else current - baseline,
            "delta_pct": None if not baseline or current is None else 100.0 * (current - baseline) / baseline}


def main(ev: Path, scratch: Path) -> int:
    pf = perf(scratch)
    (ev / "perf-final.json").write_text(json.dumps(pf, indent=1, sort_keys=True) + "\n")
    acc = load(ev / "acceptance.json")
    dbf, dbb, dbn = load(ev / "db-new-full.json"), load(ev / "db-base-compat.json"), load(ev / "db-new-compat.json")
    tests = load(ev / "tests.json") or {}
    W = pf["workloads"]

    def med(k, impl, m="wall_s"):
        x = (W.get(k) or {}).get(impl) or {}
        return (x.get(m) or {}).get("median") if m == "wall_s" else (x.get(m) or {}).get("max")
    targets = [
        target("full QA median < 220.08 s (38915db committed)", 220.08, med("qa", "new"), "<", True,
               "this code validates a SUPERSET of the baseline workload (+550 re-cropped CHIRPS files hashed and validated, provider-mask "
               "verification, rivers export, raster register); the committed baseline is reported alongside the re-measured one", "s"),
        target("full QA median < re-measured 38915db median (same session, alternating)", med("qa", "base"), med("qa", "new"), "<", True,
               "same inputs; the new code does strictly more work (see above)", "s"),
        target("full QA peak RSS ≤ 1410.8 MiB", 1410.8, med("qa", "new", "peak_rss_mib"), "<=", True, "maximum of the runs", "MiB"),
        target("processing-extents build median < 16.11 s (committed)", 16.11, med("be", "new"), "<", True,
               "outputs byte-identical to the baseline's" if W.get("be", {}).get("outputs_identical_base_vs_new_all_runs") else "OUTPUTS DIFFER", "s"),
        target("processing-extents build median < re-measured baseline", med("be", "base"), med("be", "new"), "<",
               bool(W.get("be", {}).get("outputs_identical_base_vs_new_all_runs")), "", "s"),
        target("slope generation median < 40.84 s (committed)", 40.84, med("bs", "new"), "<", True,
               "outputs byte-identical to the baseline's" if W.get("bs", {}).get("outputs_identical_base_vs_new_all_runs") else "OUTPUTS DIFFER", "s"),
        target("slope generation median < re-measured baseline", med("bs", "base"), med("bs", "new"), "<",
               bool(W.get("bs", {}).get("outputs_identical_base_vs_new_all_runs")), "", "s"),
    ]
    like, like_detail = False, {}
    if dbb and dbn:
        fb, fn = dbb["runs"][0]["fingerprint"], dbn["runs"][0]["fingerprint"]
        like_detail = {t: ("identical" if fb[t] == fn.get(t) else
                           "same rows; provenance additionally records the licensing states (internal use / distribution clearance)"
                           if t == "provenance" and fb[t]["rows"] == (fn.get(t) or {}).get("rows") else "DIFFERENT") for t in fb}
        like = all(v != "DIFFERENT" for v in like_detail.values())
    dbb2, dbn2 = load(ev / "db-base-compat-repeat.json"), load(ev / "db-new-compat-repeat.json")
    pairs = [(dbb, dbn)] + ([(dbb2, dbn2)] if dbb2 and dbn2 else [])

    def pair_target(name, getb, getn, op, comparable, why, unit, hist=None):
        """Evaluated on every alternating pair; MET only if met in each pair."""
        res = [target(name, getb(b), getn(n), op, comparable, why, unit) for b, n in pairs]
        st = ("NOT_VERIFIED" if any(r["status"] == "NOT_VERIFIED" for r in res) else
              "MET" if all(r["status"] == "MET" for r in res) else "NOT_MET")
        out = dict(res[0])
        out.update({"status": st, "per_pair": [{k: r[k] for k in ("baseline", "current", "delta_pct", "status")} for r in res],
                    "current": statistics.median([r["current"] for r in res if r["current"] is not None]) if res else None,
                    "baseline": statistics.median([r["baseline"] for r in res if r["baseline"] is not None]) if res else None})
        out["delta_pct"] = None if not out["baseline"] or out["current"] is None else 100.0 * (out["current"] - out["baseline"]) / out["baseline"]
        out["delta"] = None if out["current"] is None or out["baseline"] is None else out["current"] - out["baseline"]
        return out
    if dbb and dbn:
        q = lambda d, k, m: ((d["runs"][0]["queries"].get(k) or {}).get(m))
        targets += [
            pair_target("fresh ingestion median < re-measured 38915db ingester (same format-2 bundle, 5 DBs per pair)",
                        lambda b: b["ingest_s"]["median"], lambda n: n["ingest_s"]["median"], "<", like,
                        "identical logical rows (per-table fingerprints; provenance additionally records licensing states)", "s"),
            target("fresh ingestion median < 3.705 s (historical)", 3.705, dbn["ingest_s"]["median"], "<", False,
                   "the historical figure ingested a smaller record set (47 boundary versions, 72 coverage records, 825 inputs); reported, "
                   "not claimed as like-for-like (the like-for-like comparison is the row above)", "s"),
            target("fresh ingestion of the FULL format-3 bundle < 3.705 s (historical)", 3.705, dbf["ingest_s"]["median"] if dbf else None, "<",
                   False, "superset workload (adds 1,152 rivers, 825 raster assets); informational", "s"),
            pair_target("repeat ingestion median < re-measured 38915db (true no-op)", lambda b: b["reingest_s"]["median"],
                        lambda n: n["reingest_s"]["median"], "<", bool(dbn["all_reingests_no_op"] and like),
                        "no-op verified by fingerprints in every database", "s"),
            target("repeat ingestion median < 0.135 s (historical) and a true no-op", 0.135, dbn["reingest_s"]["median"], "<", False,
                   "historical workload differs; informational (the no-op itself is verified in every database: "
                   + str(bool(dbn["all_reingests_no_op"])) + ")", "s"),
        ]
        for cat, hist_med, hist_p95, opt in (("identify_county_point", 1.558, 3.027, "identify_county_point"),
                                             ("county_area_geodesic", 4.507, 9.224, "county_area_geodesic_stored"),
                                             ("coverage_lookup", 1.197, 2.421, "coverage_lookup")):
            why = (f"new path {opt}: same answer from the stored generated column (equality tested)" if opt != cat else
                   "same SQL on both schemas")
            targets += [
                pair_target(f"{cat} median < re-measured 38915db (same data, role, parameter stream; 600 samples after 20 warm-up)",
                            lambda b, c=cat: q(b, c, "median_ms"), lambda n, o=opt: q(n, o, "median_ms"), "<", like, why, "ms"),
                pair_target(f"{cat} P95 ≤ re-measured 38915db", lambda b, c=cat: q(b, c, "p95_ms"), lambda n, o=opt: q(n, o, "p95_ms"),
                            "<=", like, why, "ms"),
                target(f"{cat} median < {hist_med} ms (historical)", hist_med, q(dbn, opt, "median_ms"), "<", False,
                       "historical database held 47 boundary versions (now 94: both sources); informational", "ms"),
                target(f"{cat} P95 ≤ {hist_p95} ms (historical)", hist_p95, q(dbn, opt, "p95_ms"), "<=", False, "informational", "ms"),
            ]
    ev_files = {p.relative_to(ev).as_posix(): sha(p) for p in sorted(ev.rglob("*")) if p.is_file()
                and p.name not in ("m3-final-acceptance.json", "m3-final-acceptance.md")}
    meta = acc["meta"]
    gates = meta["gates"]
    by = {c["id"]: c for c in acc["checks"]}
    doc = {"format": "pe-m3-final-acceptance/1", "milestone": "M3 — Environmental and Geographic Foundation (final)",
           "technical_decision": meta["m3_decision"], "external_distribution": meta["external_distribution"],
           "owner_decisions": meta["owner_decisions"], "generated_from": "acceptance.json " + meta["generated_utc"],
           "gates": {g: {**v, "not_passing": [{"id": i, "status": by[i]["status"], "measured": by[i]["measured"], "note": by[i]["note"]}
                                               for i in v["failing_checks"] if i in by]} for g, v in gates.items()},
           "summary": acc["summary"],
           "distribution_clearance": acc["sections"].get("distribution_clearance"),
           "database": None if not dbf else {k: dbf[k] for k in ("bundle_sha256", "bundle_format", "accepted_layers", "layer_gates",
                                                                  "identical_logical_results", "all_verifications_zero", "all_reingests_no_op",
                                                                  "schema_and_privileges_clean", "ingest_s", "reingest_s", "environment")}
           | {"runs": [{k: r[k] for k in ("run", "database", "migrations_applied", "counts", "verify", "verify_after_reingest",
                                          "reingest_changed_nothing", "schema_findings", "privilege_audit_findings", "ingest_s", "reingest_s")}
                       for r in dbf["runs"]]},
           "performance_targets": targets, "performance": pf,
           "db_like_for_like": {"identical_logical_results_base_vs_new": like, "per_table": like_detail,
                                "base": dbb and {k: dbb[k] for k in ("ingest_s", "reingest_s", "code")} | {"queries": dbb["runs"][0]["queries"]},
                                "new": dbn and {k: dbn[k] for k in ("ingest_s", "reingest_s", "code")} | {"queries": dbn["runs"][0]["queries"]}},
           "tests": tests, "environment": {"python": platform.python_version(), "platform": platform.platform()},
           "evidence_files": ev_files}
    (ev / "m3-final-acceptance.json").write_text(json.dumps(doc, indent=1, sort_keys=True, default=str) + "\n")

    def f(x, d=3):
        return "—" if x is None else (f"{x:.{d}f}" if isinstance(x, float) else str(x))
    L = ["# M3 final acceptance evidence (generated from run outputs)", "",
         f"**Technical decision: {meta['m3_decision']}**", "", f"**External distribution: {meta['external_distribution']}**", "",
         f"Owner decisions applied: {', '.join(meta['owner_decisions']['approved_ids'])}.", "",
         "## Gates", "", "| Gate | Status | Own | Depends on | Approvals / not passing |", "|---|---|---|---|---|"]
    for g, v in gates.items():
        dep = ", ".join(f"{k}: {x}" for k, x in v.get("depends_on_status", {}).items()) or "—"
        extra = "; ".join(f"`{i}`" for i in v["failing_checks"]) or "; ".join(a.split(" — ")[0] for a in v["approvals"]) or "—"
        L.append(f"| {g} | **{v['status']}** | {v['own_status']} | {dep} | {extra} |")
    L += ["", f"Checks: {json.dumps(acc['summary'])}.", "", "## Database (disposable)", ""]
    if dbf:
        L += [f"- {len(dbf['runs'])} independent databases, bundle `{dbf['bundle_sha256'][:16]}…` ({dbf['bundle_format']}): identical logical "
              f"results **{dbf['identical_logical_results']}**, verifier all zero **{dbf['all_verifications_zero']}**, re-ingest no-op "
              f"**{dbf['all_reingests_no_op']}**, schema + privileges clean **{dbf['schema_and_privileges_clean']}**.",
              f"- Accepted layers: {', '.join(dbf['accepted_layers'])}.", "", "| Table | Rows (run 1) |", "|---|---|"]
        c = dbf["runs"][0]["counts"]
        L += [f"| {k} | {json.dumps(v) if isinstance(v, dict) else v} |" for k, v in c.items()]
    L += ["", "## Performance targets", "", "| Target | Baseline | Current | Δ % | Like-for-like | Status | Note |", "|---|---|---|---|---|---|---|"]
    for t in targets:
        L.append(f"| {t['target']} | {f(t['baseline'])} | {f(t['current'])} | {f(t['delta_pct'], 1)} | {t['like_for_like']} | **{t['status']}** | {t['note']} |")
    L += ["", "## Timed runs", "", "| Workload | Impl | Runs (s) | Median s | Peak RSS max MiB |", "|---|---|---|---|---|"]
    for k, w in W.items():
        for impl in ("base", "new"):
            x = w.get(impl) or {}
            if x.get("wall_s"):
                L.append(f"| {w['label']} | {impl} | {', '.join(f(r['wall_s'], 2) for r in x['runs'])} | {f(x['wall_s']['median'], 2)} | "
                         f"{f(x['peak_rss_mib']['max'], 1)} |")
    L += ["", "## Tests", ""] + [f"- **{k}**: {json.dumps(v)}" for k, v in tests.items()]
    L += ["", "## Evidence files", "", "| File | SHA-256 |", "|---|---|"] + [f"| `{k}` | `{v}` |" for k, v in ev_files.items()]
    (ev / "m3-final-acceptance.md").write_text("\n".join(L) + "\n")
    print(meta["m3_decision"], sum(t["status"] == "MET" for t in targets), "met /", len(targets))
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
