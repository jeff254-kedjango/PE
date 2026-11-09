"""Summarize the incremental-validation campaign (raw JSON → markdown tables + acceptance verdicts).

    python dev/bench/summarize_insar_incremental.py RESULTS_DIR > summary.md

Every verdict is computed here from the raw observations; nothing is typed in by hand. Rules:
  * medians over ALL measured runs of a cell (warm-ups excluded); per-round medians listed;
  * P95 only with ≥ 100 observations, P99 only with ≥ 1,000 — otherwise "NOT VERIFIED";
  * where several criteria apply to one measurement, ALL must pass (the strictest bound is shown);
  * a missing file / cell is NOT VERIFIED, never a pass.
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

SCALES = (1, 10, 50, 100)
SCEN = ("A", "B", "C")
SCEN_NAME = {"A": "0 % changed", "B": "one AOI changed", "C": "100 % changed"}


def load(d: Path, name: str):
    p = d / name
    return json.loads(p.read_text()) if p.exists() else None


def pct(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def stats(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return None
    return {"n": len(xs), "median": statistics.median(xs), "min": min(xs), "max": max(xs),
            "p95": pct(xs, 0.95) if len(xs) >= 100 else None}


def fmt(v, nd=0):
    return "—" if v is None else f"{v:,.{nd}f}"


def cell(d: dict, scen: str, var: str):
    """(measured runs pooled, per-round run lists) of one scenario × variant."""
    runs, rounds = [], []
    for rr in d["rounds"]:
        rs = [r for r in rr.get(scen, {}).get(var, {}).get("runs", []) if not r.get("warmup")]
        rounds.append(rs)
        runs += rs
    return runs, rounds


def stage_ms(r, st):
    return r["stages"][st]["seconds"] * 1000


def verdict(ok):
    return "**PASS**" if ok is True else ("**FAIL**" if ok is False else "NOT VERIFIED")


def main() -> int:
    d = Path(sys.argv[1])
    out = []
    acc_rows = []
    gen = {k: load(d, f"incremental-x{k}.json") for k in SCALES}
    publish_cand = []
    # ---------------------------------------------------------------- generation workload
    out.append("### Finalize / stand-alone validation / publication per scenario (ms; measured runs pooled)\n")
    out.append("| Scale | Scenario | Variant | n | finalize median [rounds] (min–max) | validate median [rounds] (min–max) "
               "| publish median | peak tree PSS MiB median [rounds] | CPU s median | disk read / write MiB median |")
    out.append("|---|---|---|---:|---|---|---:|---|---:|---|")
    med = {}
    for k in SCALES:
        g = gen[k]
        if g is None:
            continue
        variants = list(g["variants"])
        for sc in SCEN:
            for v in variants:
                runs, rounds = cell(g["scales"][str(k)], sc, v)
                if not runs:
                    continue
                f = stats([stage_ms(r, "finalize") for r in runs])
                va = stats([stage_ms(r, "validate") for r in runs])
                pu = stats([stage_ms(r, "publish") for r in runs])
                pk = stats([r["peak_tree_pss_mib"] for r in runs])
                cpu = stats([r.get("cpu_s") for r in runs])
                rd = stats([(r.get("io") or {}).get("read_bytes", 0) / 2**20 for r in runs])
                wr = stats([(r.get("io") or {}).get("write_bytes", 0) / 2**20 for r in runs])
                rf = " / ".join(fmt(statistics.median([stage_ms(r, "finalize") for r in rs])) for rs in rounds if rs)
                rv = " / ".join(fmt(statistics.median([stage_ms(r, "validate") for r in rs])) for rs in rounds if rs)
                rp = " / ".join(fmt(statistics.median([r["peak_tree_pss_mib"] for r in rs]), 1) for rs in rounds if rs)
                med[(k, sc, v)] = {"finalize": f["median"], "validate": va["median"], "publish": pu["median"],
                                   "peak": pk["median"], "peak_rounds": [statistics.median([r["peak_tree_pss_mib"] for r in rs])
                                                                         for rs in rounds if rs], "n": f["n"]}
                if v == "cand":
                    publish_cand += [stage_ms(r, "publish") for r in runs]
                out.append(f"| {k}× | {sc} | {v} | {f['n']} | {fmt(f['median'])} [{rf}] ({fmt(f['min'])}–{fmt(f['max'])}) "
                           f"| {fmt(va['median'])} [{rv}] ({fmt(va['min'])}–{fmt(va['max'])}) | {fmt(pu['median'])} "
                           f"| {fmt(pk['median'], 1)} [{rp}] | {fmt(cpu and cpu['median'], 2)} "
                           f"| {fmt(rd and rd['median'], 1)} / {fmt(wr and wr['median'], 1)} |")
    out.append("")
    # scenario accounting + reuse accounting
    out.append("### Scenario size and validation-reuse accounting (candidate; identical in every measured run unless noted)\n")
    out.append("| Scale | Scenario | changed artifacts / bytes / rows (of total) | stage | source | checks reused / scanned "
               "(local · cross) | rejections | artifacts eligible / reused / fully validated (of) | MiB hashed | MiB scanned | "
               "hash wall ms | receipt load+match ms | wait for input digests ms | semantic wall ms | queries |")
    out.append("|---|---|---|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for k in SCALES:
        g = gen[k]
        if g is None:
            continue
        sa = g["scales"][str(k)]["scenario_accounting"]
        for sc in SCEN:
            runs, _ = cell(g["scales"][str(k)], sc, "cand")
            if not runs:
                continue
            a = sa[sc]
            for stg, key in (("finalize", "finalize_receipts"), ("validate", "validate_receipts")):
                reps = [r["workload"].get(key) for r in runs if r["workload"].get(key)]
                if not reps:
                    continue
                r0 = reps[0]
                same = all((x["checks"], x["rejections"], x["artifacts"]) == (r0["checks"], r0["rejections"], r0["artifacts"])
                           for x in reps)
                ch = r0["checks"]
                tm = [x["timings_ms"] for x in reps]
                medt = lambda key2: statistics.median([t.get(key2, 0) for t in tm])  # noqa: E731
                art = r0["artifacts"]
                out.append(
                    f"| {k}× | {sc} | {a['changed_artifacts']} / {a['changed_bytes'] / 2**20:.1f} MiB / {a['changed_rows']:,} "
                    f"(of {a['data_artifacts']} / {a['data_bytes_base'] / 2**20:.1f} MiB / {a['data_rows']:,}; {a['changed_bytes_pct']} % of bytes) "
                    f"| {stg} | {r0['source'].get('relation')} {'trusted' if r0['source'].get('trusted') else 'untrusted: ' + str(r0['source'].get('reason'))} "
                    f"| {ch['reused']} / {ch['computed']} ({ch['artifact_local']['reused']}+{ch['cross_artifact']['reused']} · "
                    f"{ch['artifact_local']['computed']}+{ch['cross_artifact']['computed']}) | {r0['rejections'] or '—'} "
                    f"| {art['eligible']} / {art['reused']} / {art['fully_validated']} (of {art['total']}) "
                    f"| {r0['bytes'].get('hashed', 0) / 2**20:.1f} | {r0['bytes']['semantically_processed'] / 2**20:.1f} "
                    f"| {medt('hash_wall_ms') or medt('hash_busy_ms'):.0f} "
                    f"| {medt('receipt_load_ms') + medt('receipt_match_ms'):.1f} | {medt('receipt_wait_ms'):.1f} "
                    f"| {medt('semantic_wall_ms'):.0f} | {r0.get('queries')} |" + ("" if same else " (varied across runs)"))
                # acceptance of reuse
                if sc == "A":
                    ok = art["eligible"] == art["total"] and art["reused"] == art["eligible"] and ch["computed"] == 0
                    acc_rows.append((f"{k}× A {stg}: 100 % of eligible artifact-local validations reused; every artifact hashed",
                                     f"eligible {art['eligible']}/{art['total']}, reused {art['reused']}, scanned checks {ch['computed']}, "
                                     f"hashed {r0['bytes'].get('hashed', 0) / 2**20:.1f} ≥ data {r0['bytes']['data_artifacts'] / 2**20:.1f} MiB",
                                     ok and same and r0["bytes"].get("hashed", 0) >= r0["bytes"]["data_artifacts"]))
                elif sc == "B":
                    ok = art["fully_validated"] == a["changed_artifacts"] and art["reused"] == art["eligible"] == art["total"] - a["changed_artifacts"]
                    acc_rows.append((f"{k}× B {stg}: changed artifacts fully validated, eligible unchanged reused",
                                     f"changed {a['changed_artifacts']} → fully validated {art['fully_validated']}; eligible {art['eligible']} → reused {art['reused']}",
                                     ok and same))
                else:
                    ok = ch["reused"] == 0 and art["fully_validated"] == art["total"]
                    acc_rows.append((f"{k}× C {stg}: full validation, no reuse", f"reused {ch['reused']}, fully validated {art['fully_validated']}/{art['total']}",
                                     ok and same))
    out.append("")
    # ---------------------------------------------------------------- startup
    st = {k: load(d, f"startup-x{k}.json") for k in SCALES}
    sth = {k: load(d, f"startup-hist-x{k}.json") for k in SCALES}
    out.append("### API cold start (fresh process tree: import + lifespan incl. validator; ready = first bundle served)\n")
    out.append("| Scale | Variant | n | startup ms median [rounds] (min–max) | import ms | lifespan ms | first request ms "
               "| peak tree PSS MiB median [rounds] | CPU s | candidate phases (median ms) |")
    out.append("|---|---|---:|---|---:|---:|---:|---|---:|---|")
    smed = {}
    for k in SCALES:
        for src in (st[k], sth[k]):
            if src is None:
                continue
            for v in src["variants"]:
                runs, rounds = [], []
                for rr in src["rounds"]:
                    rs = rr.get(v, {}).get("runs", [])
                    rounds.append(rs)
                    runs += rs
                if not runs:
                    continue
                s = stats([r["workload"]["startup_ms"] for r in runs])
                imp = stats([r["workload"].get("import_ms") for r in runs])
                lif = stats([r["workload"].get("lifespan_ms") for r in runs])
                fr = stats([r["workload"].get("first_request_ms") for r in runs])
                pk = stats([r["peak_tree_pss_mib"] for r in runs])
                cpu = stats([r.get("cpu_s") for r in runs])
                smed[(k, v)] = {"startup": s["median"], "peak": pk["median"], "n": s["n"],
                                "peak_rounds": [statistics.median([r["peak_tree_pss_mib"] for r in rs]) for rs in rounds if rs]}
                ph = ""
                phases = [r["workload"].get("phases_ms") for r in runs if r["workload"].get("phases_ms")]
                if phases:
                    ph = ", ".join(f"{p.replace('_ms', '')} {statistics.median([x.get(p, 0) for x in phases]):,.0f}"
                                   for p in ("validation_ms", "connect_ms", "load_spatial_ms", "bundles_ms", "finish_ms", "lifespan_to_ready_ms"))
                    vr = [r["workload"].get("validator_peak_rss_mib") for r in runs if r["workload"].get("validator_peak_rss_mib")]
                    if vr:
                        ph += f"; validator peak RSS {statistics.median(vr):.0f} MiB"
                    rc = [r["workload"].get("receipts") for r in runs if r["workload"].get("receipts")]
                    if rc:
                        ph += f"; checks reused {rc[0]['checks']['reused']}/{rc[0]['checks']['total']}, hashed {rc[0]['bytes'].get('hashed', 0) / 2**20:.0f} MiB"
                rnd = " / ".join(fmt(statistics.median([r["workload"]["startup_ms"] for r in rs])) for rs in rounds if rs)
                rp = " / ".join(fmt(x, 0) for x in smed[(k, v)]["peak_rounds"])
                out.append(f"| {k}× | {v} | {s['n']} | {fmt(s['median'])} [{rnd}] ({fmt(s['min'])}–{fmt(s['max'])}) | {fmt(imp and imp['median'])} "
                           f"| {fmt(lif and lif['median'])} | {fmt(fr and fr['median'], 1)} | {fmt(pk['median'], 1)} [{rp}] | {fmt(cpu and cpu['median'], 2)} | {ph} |")
    out.append("")
    # ---------------------------------------------------------------- acceptance
    rows = []

    def ratio(a, b):
        return None if a is None or b is None else a / b

    for k in SCALES:
        for sc in ("A", "B"):
            c, s_, cu = (med.get((k, sc, v)) for v in ("cand", "selA", "cur"))
            if not (c and s_ and cu):
                rows.append((f"Validation {k}× {sc}", "missing data", None))
                continue
            lim_a = 1.10 if k == 1 else 1.15
            bounds = [lim_a * s_["validate"]] + ([0.75 * cu["validate"]] if k > 1 else [])
            ok = c["validate"] <= min(bounds)
            rows.append((f"Stand-alone validation {k}× {SCEN_NAME[sc]}: ≤ {lim_a:.0%} of selA" + (" AND ≤ 75 % of cur" if k > 1 else ""),
                         f"{c['validate']:,.0f} ms vs bound {min(bounds):,.0f} (selA {s_['validate']:,.0f}, cur {cu['validate']:,.0f}; "
                         f"{ratio(c['validate'], s_['validate']):.0%} of selA, improvement vs cur {1 - ratio(c['validate'], cu['validate']):.0%})", ok))
            bounds = [1.10 * s_["finalize"]] + ([0.80 * cu["finalize"]] if k >= 50 else [])
            ok = c["finalize"] <= min(bounds)
            rows.append((f"Finalize {k}× {SCEN_NAME[sc]}: ≤ 110 % of selA" + (" AND ≤ 80 % of cur" if k >= 50 else ""),
                         f"{c['finalize']:,.0f} ms vs bound {min(bounds):,.0f} (selA {s_['finalize']:,.0f}, cur {cu['finalize']:,.0f}; "
                         f"{ratio(c['finalize'], s_['finalize']):.0%} of selA, improvement vs cur {1 - ratio(c['finalize'], cu['finalize']):.0%})", ok))
        c, cu = med.get((k, "C", "cand")), med.get((k, "C", "cur"))
        if c and cu:
            rows.append((f"Stand-alone validation {k}× 100 % changed: full validation, ≤ 110 % of cur",
                         f"{c['validate']:,.0f} vs {cu['validate']:,.0f} ms ({ratio(c['validate'], cu['validate']):.0%})", c["validate"] <= 1.10 * cu["validate"]))
            rows.append((f"Finalize {k}× 100 % changed: ≤ 110 % of cur",
                         f"{c['finalize']:,.0f} vs {cu['finalize']:,.0f} ms ({ratio(c['finalize'], cu['finalize']):.0%})", c["finalize"] <= 1.10 * cu["finalize"]))
        # memory per scenario
        for sc in SCEN:
            c, cu, h, s_ = (med.get((k, sc, v)) for v in ("cand", "cur", "hist", "selA"))
            if not (c and cu):
                continue
            worst = max(c["peak_rounds"])
            rows.append((f"Peak whole-workload memory {k}× {sc}: ≤ 105 % of cur (worst candidate round)",
                         f"{worst:.1f} vs cur {cu['peak']:.1f} MiB ({worst / cu['peak']:.0%})", worst <= 1.05 * cu["peak"]))
            if h:
                rows.append((f"… ≤ 115 % of 7d30e6f, {k}× {sc}", f"{worst:.1f} vs {h['peak']:.1f} MiB ({worst / h['peak']:.0%}; hist n={h['n']})",
                             worst <= 1.15 * h["peak"]))
            if s_ and k >= 10:
                rows.append((f"… ≥ 25 % below selA, {k}× {sc}", f"{worst:.1f} vs {s_['peak']:.1f} MiB ({worst / s_['peak'] - 1:+.0%})",
                             worst <= 0.75 * s_["peak"]))
    if publish_cand:
        p = stats(publish_cand)
        rows.append(("Publication P95 ≤ 100 ms (candidate, every measured run, all scales and scenarios)",
                     f"P95 {fmt(p['p95'], 1)} ms, median {p['median']:.1f}, max {p['max']:.1f}, n {p['n']}",
                     None if p["p95"] is None else p["p95"] <= 100))
    for k in SCALES:
        c, s_, cu, h = (smed.get((k, v)) for v in ("cand", "selA", "cur", "hist"))
        if not (c and s_ and cu):
            rows.append((f"API cold start {k}×", "missing data", None))
            continue
        need = {1: None, 10: 0.90, 50: 0.85, 100: 0.85}[k]
        bounds = [1.10 * s_["startup"]] + ([need * cu["startup"]] if need else [])
        rows.append((f"API cold start P50 {k}×: ≤ 110 % of selA" + (f" AND ≥ {1 - need:.0%} faster than cur" if need else ""),
                     f"{c['startup']:,.0f} ms vs bound {min(bounds):,.0f} (selA {s_['startup']:,.0f}, cur {cu['startup']:,.0f}; "
                     f"{c['startup'] / s_['startup']:.0%} of selA, improvement vs cur {1 - c['startup'] / cu['startup']:.0%}; n={c['n']})",
                     c["startup"] <= min(bounds)))
        worst = max(c["peak_rounds"])
        rows.append((f"API cold-start memory {k}×: ≤ 105 % of cur", f"{worst:.0f} vs {cu['peak']:.0f} MiB ({worst / cu['peak']:.0%})", worst <= 1.05 * cu["peak"]))
        if h:
            rows.append((f"… ≤ 115 % of 7d30e6f {k}×", f"{worst:.0f} vs {h['peak']:.0f} MiB ({worst / h['peak']:.0%}; hist n={h['n']})", worst <= 1.15 * h["peak"]))
        if k >= 10:
            rows.append((f"… ≥ 25 % below selA {k}×", f"{worst:.0f} vs {s_['peak']:.0f} MiB ({worst / s_['peak'] - 1:+.0%})", worst <= 0.75 * s_["peak"]))
    # stability
    for name in sorted(p.name for p in d.glob("stability-*.json")):
        s = load(d, name)
        rows.append((f"Stability {name[:-5]}: settled memory cycles 16–20 vs 6–10 ≤ +10 %",
                     f"{s['median_settled_cycles_6_10_mib']} → {s['median_settled_cycles_16_20_mib']} MiB ({s['growth_pct']:+.2f} %), "
                     f"slope {s['settled_slope_mib_per_cycle']} MiB/cycle, peak {s['peak_tree_pss_mib']}, OOM {s['oom_kills_during']}",
                     s["growth_pct"] <= 10 and s["oom_kills_during"] == 0))
    for name in sorted(p.name for p in d.glob("concurrent-*.json")):
        s = load(d, name)
        outs = [o.get("outcome") for o in s["workload"].get("outcomes", [])]
        rows.append((f"Concurrent {name[:-5]}", f"n={s['n']} env={s['env']}: outcomes {outs}; peak tree PSS {s['peak_tree_pss_mib']} MiB; "
                     f"OOM {s['oom_kills_during']}; swap Δ {s['host_swap_used_delta_mib']} MiB", None))
    out.append("### Acceptance (computed)\n")
    out.append("| Requirement | Measured | Status |")
    out.append("|---|---|---|")
    for r, m, ok in rows + acc_rows:
        out.append(f"| {r} | {m} | {verdict(ok)} |")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
