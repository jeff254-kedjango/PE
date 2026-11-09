"""Tables of the InSAR memory amendment (dev/bench/RESULTS.md) from insar_memory_bench.py /
insar_load_bench.py result files.

    python dev/bench/summarize_insar_memory.py RESULTS_DIR [--observations FILE]

Verdict rules (the amendment's §5): a scale PASSES the historical ceiling only if ALL THREE round
medians of the candidate's peak whole-workload PSS are ≤ 115 % of the reproduced 7d30e6f median
(median of its three round medians), and the improvement criterion only if all three are ≤ 75 % of
the reproduced selected-A median. P95 needs ≥ 100 observations, P99 ≥ 1,000.
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

VAR = ("hist", "selA", "cand")
NAMES = {"hist": "7d30e6f", "selA": "aa139db (selected A)", "cand": "candidate"}


def load(d: Path, name: str):
    p = d / name
    return json.loads(p.read_text()) if p.exists() else None


def pct(xs, p):
    xs = sorted(xs)
    k = max(0, min(len(xs) - 1, -(-len(xs) * p // 100) - 1))
    return xs[int(k)]


def stat(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return "—"
    s = f"median {statistics.median(xs):,.1f}, min {min(xs):,.1f}, max {max(xs):,.1f}, n {len(xs)}"
    s += f", P95 {pct(xs, 95):,.1f}" if len(xs) >= 100 else ", P95 NOT VERIFIED (n < 100)"
    s += f", P99 {pct(xs, 99):,.1f}" if len(xs) >= 1000 else ""
    return s


def generation(d: Path, obs: list):
    g = load(d, "memory-generation.json")
    if not g:
        return
    print("### Peak whole-workload memory (tree PSS, MiB) and verdicts\n")
    print("| Scale | 7d30e6f rounds (median) | selected A rounds (median) | candidate rounds | candidate max | ≤ 115 % of 7d30e6f | ≥ 25 % below selected A |")
    print("|---|---|---|---|---:|---|---|")
    for scale, res in g["scales"].items():
        rm = {v: [r[v]["round_median_peak_tree_pss_mib"] for r in res["rounds"] if v in r] for v in VAR}
        if not all(rm.values()):
            continue
        med = {v: statistics.median(rm[v]) for v in VAR}
        mx = max(max(r["cand"]["peak_tree_pss_mib"]) for r in res["rounds"])
        ceil, goal = 1.15 * med["hist"], 0.75 * med["selA"]
        hist_ok = all(x <= ceil for x in rm["cand"])
        imp_ok = all(x <= goal for x in rm["cand"])
        worst = max(rm["cand"])
        improvement = ("n/a (1×: no improvement target)" if scale == "1" else
                       f"≤ {goal:.1f}: **{'PASS' if imp_ok else 'NOT MET'}** (−{(1 - worst / med['selA']) * 100:.0f} % worst round)")
        print(f"| {scale}× | {' / '.join(f'{x:.1f}' for x in rm['hist'])} ({med['hist']:.1f}) "
              f"| {' / '.join(f'{x:.1f}' for x in rm['selA'])} ({med['selA']:.1f}) "
              f"| {' / '.join(f'{x:.1f}' for x in rm['cand'])} | {mx:.1f} "
              f"| ≤ {ceil:.1f}: **{'PASS' if hist_ok else 'NOT MET'}** ({worst / med['hist'] * 100:.0f} % worst round) "
              f"| {improvement} |")
    print()
    print("### Per stage (medians over all measured runs; MiB of tree PSS: entry → peak (+increment) → after)\n")
    print("| Scale | Variant | prepare | finalize | publish | validate | end-to-end peak | anon / file at peak | swap | OOM kills |")
    print("|---|---|---|---|---|---|---:|---|---:|---:|")
    for scale, res in g["scales"].items():
        for v in VAR:
            runs = [x for r in res["rounds"] if v in r for x in r[v]["runs"]]
            if not runs:
                continue
            cells = []
            for st in ("prepare", "finalize", "publish", "validate"):
                m = lambda k: statistics.median(x["stages"][st][k] for x in runs if x["stages"].get(st) and x["stages"][st][k] is not None)  # noqa: E731
                cells.append(f"{m('entry_mib'):.0f} → {m('peak_mib'):.0f} (+{m('increment_mib'):.0f}) → {m('after_mib'):.0f}")
            pk = statistics.median(x["peak_tree_pss_mib"] for x in runs)
            an = statistics.median(x["peak_tree_pss_anon_mib"] for x in runs)
            fi = statistics.median(x["peak_tree_pss_file_mib"] for x in runs)
            sw = max(x["peak_tree_swap_mib"] for x in runs)
            oom = sum(x["oom_kills_during"] for x in runs)
            print(f"| {scale}× | {NAMES[v]} | " + " | ".join(cells) + f" | {pk:.0f} | {an:.0f} / {fi:.0f} | {sw:.0f} | {oom} |")
            for i, x in enumerate(runs):
                obs.append((scale, v, i + 1, x["peak_tree_pss_mib"], x["stages"]["finalize"]["seconds"] * 1000,
                            x["stages"]["publish"]["seconds"] * 1000, x["stages"]["validate"]["seconds"] * 1000))
    print()
    print("### Time (ms; all measured runs pooled; round medians in brackets)\n")
    print("| Scale | Variant | finalize | publish | validate (stand-alone) |")
    print("|---|---|---|---|---|")
    for scale, res in g["scales"].items():
        for v in VAR:
            if not all(v in r for r in res["rounds"]):
                continue
            def st_ms(stage):
                pooled = [x["stages"][stage]["seconds"] * 1000 for r in res["rounds"] for x in r[v]["runs"]]
                rmeds = [statistics.median(x["stages"][stage]["seconds"] * 1000 for x in r[v]["runs"]) for r in res["rounds"]]
                return f"{stat(pooled)} [{' / '.join(f'{m:,.0f}' for m in rmeds)}]"
            print(f"| {scale}× | {NAMES[v]} | {st_ms('finalize')} | {st_ms('publish')} | {st_ms('validate')} |")
    print()
    print("### Candidate finalize stages (ms, median) and plan\n")
    for scale, res in g["scales"].items():
        runs = [x for r in res["rounds"] if "cand" in r for x in r["cand"]["runs"]]
        if not runs:
            continue
        keys = runs[0]["workload"].get("finalize_timings_ms", {}).keys()
        print(f"- {scale}×: " + ", ".join(f"{k.replace('_ms', '')} {statistics.median(x['workload']['finalize_timings_ms'][k] for x in runs):,.0f}" for k in keys)
              + f"; plan: per_aoi={runs[0]['workload']['plan']['per_aoi']}, workers={runs[0]['workload']['plan']['workers']}, "
              f"estimate {runs[0]['workload']['plan']['estimate_bytes'] / 2**20:.0f} MiB")
    print()


def startup(d: Path):
    files = sorted(d.glob("startup-x*.json"), key=lambda p: int(p.stem.split("x")[1]))
    if not files:
        return
    print("### API cold start (fresh process tree: import + lifespan incl. the validator; PSS MiB / ms)\n")
    print("| Scale | Variant | peak tree PSS rounds (median) | ratio vs 7d30e6f | startup ms rounds (median) | ratio vs 7d30e6f | processes |")
    print("|---|---|---|---:|---|---:|---:|")
    for f in files:
        s = json.loads(f.read_text())
        rm = {v: [r[v]["round_median_peak_tree_pss_mib"] for r in s["rounds"] if v in r] for v in VAR}
        rt = {v: [r[v]["round_median_startup_ms"] for r in s["rounds"] if v in r] for v in VAR}
        for v in VAR:
            if not rm[v]:
                continue
            procs = max(x["max_processes"] for r in s["rounds"] if v in r for x in r[v]["runs"])
            print(f"| {s['scale']}× | {NAMES[v]} | {' / '.join(f'{x:.0f}' for x in rm[v])} ({statistics.median(rm[v]):.0f}) "
                  f"| {statistics.median(rm[v]) / statistics.median(rm['hist']) * 100:.0f} % "
                  f"| {' / '.join(f'{x:,.0f}' for x in rt[v])} ({statistics.median(rt[v]):,.0f}) "
                  f"| {statistics.median(rt[v]) / statistics.median(rt['hist']) * 100:.0f} % | {procs} |")
    print()


def stability(d: Path):
    files = sorted(d.glob("stability-*.json"))
    if not files:
        return
    print("### Memory stability (one long-lived process, 5 warm-up + 20 validations; settled tree PSS MiB)\n")
    print("| Run | cycles 6–10 median | cycles 16–20 median | growth | slope MiB / cycle | peak | settled per measured cycle |")
    print("|---|---:|---:|---:|---:|---:|---|")
    for f in files:
        s = json.loads(f.read_text())
        series = " ".join(f"{c['settled_pss_mib']:.0f}" for c in s["cycles"] if not c["warmup"])
        print(f"| {s['variant']} {s['scale']}× | {s['median_settled_cycles_6_10_mib']:.1f} | {s['median_settled_cycles_16_20_mib']:.1f} "
              f"| {s['growth_pct']:+.2f} % | {s['settled_slope_mib_per_cycle']:+.3f} | {s['peak_tree_pss_mib']:.0f} | {series} |")
    print()


def concurrent(d: Path):
    files = sorted(d.glob("concurrent-*.json"))
    if not files:
        return
    print("### Concurrent validations (one measured process tree)\n")
    print("| Run | n | budget env | peak tree PSS MiB | processes | outcomes | waited s | max running at once | wall s | OOM kills |")
    print("|---|---:|---|---:|---:|---|---|---:|---:|---:|")
    for f in files:
        s = json.loads(f.read_text())
        outs = s.get("workload", {}).get("outcomes", [])
        outc = [o.get("outcome") for o in outs]
        ivs = [(o["admitted_at"], o["end"]) for o in outs if o.get("admitted_at")]
        peak_running = max((sum(1 for a, b in ivs if a <= t < b) for t, _ in ivs), default=None)
        waits = ", ".join(f"{o.get('waited_s')}" for o in outs)
        print(f"| {f.stem} | {s['n']} | {' '.join(s['env']) or 'detected'} | {s['peak_tree_pss_mib']:.0f} | {s['max_processes']} "
              f"| {', '.join(str(o)[:60] for o in outc)} | {waits} | {peak_running} | {s['wall_s']} | {s['oom_kills_during']} |")
    print()


def load_runs(d: Path):
    files = [d / f"load-{v}.json" for v in ("hist", "selA", "cand")]
    if not any(f.exists() for f in files):
        return
    print("### API load (InSAR endpoints only; 2 uvicorn workers; identical client configuration)\n")
    print("| Variant | Phase | offered → achieved rps | sustained | requests | P50 / P95 / P99 ms | errors | 503 shed | server tree PSS MiB start → end (peak; first → last minute median; slope /min) | worker PSS peak | CPU ms/req | foreign cores |")
    print("|---|---|---|---|---:|---|---:|---:|---|---:|---:|---:|")
    for f in files:
        if not f.exists():
            continue
        L = json.loads(f.read_text())
        for ph in L["phases"]:
            a = ph["aggregate_ms"]
            r = ph["resources"]
            ps = r["server_pss_mib"]
            print(f"| {NAMES[L['variant']]} | {ph['label']} | {ph.get('offered_rps') or 'unpaced'} → {ph['achieved_rps']} "
                  f"| {'—' if ph.get('sustained') is None else ('yes' if ph['sustained'] else '**NO**')} | {ph['requests']:,} "
                  f"| {a.get('p50', '—')} / {a.get('p95', 'NV')} / {a.get('p99', 'NV')} | {ph['unexpected_errors']} | {ph['shed_503']} "
                  f"| {ps['start']} → {ps['end']} ({ps['peak']}; {ps['first_minute_median']} → {ps['last_minute_median']}; {ps['slope_mib_per_min']}) "
                  f"| {r['worker_pss_mib_peak']} | {r['server_cpu_ms_per_request']} | {r['foreign_cores'].get('median')} |")
    print()
    for f in files:
        if not f.exists():
            continue
        L = json.loads(f.read_text())
        for ph in L["phases"]:
            print(f"- {NAMES[L['variant']]} / {ph['label']} per endpoint (P50 / P95 / P99 ms; NV = not verified, too few observations): "
                  + "; ".join(f"{k} {e.get('p50', e.get('median'))} / {e.get('p95', 'NV')} / {e.get('p99', 'NV')} (n {e['n']})"
                              for k, e in ph["endpoints"].items()))
    print()


def main() -> int:
    d = Path(sys.argv[1])
    obs: list = []
    generation(d, obs)
    startup(d)
    stability(d)
    concurrent(d)
    load_runs(d)
    if "--observations" in sys.argv:
        out = Path(sys.argv[sys.argv.index("--observations") + 1])
        lines = ["# Individual observations — memory amendment generation runs", "",
                 "scale, variant, run, peak tree PSS MiB, finalize ms, publish ms, validate ms", ""]
        lines += [f"{s}×, {NAMES[v]}, {i}, {p:.1f}, {fz:.1f}, {pb:.1f}, {vl:.1f}" for s, v, i, p, fz, pb, vl in obs]
        out.write_text("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
