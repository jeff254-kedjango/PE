"""Tables of the InSAR dataset milestone (dev/bench/RESULTS.md appendix) from the result files of
insar_scale_bench.py (generation.json, api.json) and insar_load_bench.py (load-<variant>.json).

    python dev/bench/summarize_insar.py RESULTS_DIR
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

VARIANTS = ("orig", "base", "new")


def _load(d: Path, name: str):
    p = d / name
    return json.loads(p.read_text()) if p.exists() else None


def _rounds(res, variant, key, stat="median"):
    return [r[variant]["summary"][key][stat] for r in res["rounds"] if variant in r and key in r[variant]["summary"]
            and stat in r[variant]["summary"][key]]


def _pooled(res, variant, key):
    xs = []
    for r in res["rounds"]:
        if variant in r:
            xs += r[variant]["samples"].get(key, [])
    return xs


def f(x, nd=0):
    return "—" if x is None else (f"{x:,.{nd}f}" if isinstance(x, (int, float)) else str(x))


def generation(d: Path):
    g = _load(d, "generation.json")
    if not g:
        return
    print("## Generation per scale (median of per-round medians; rounds listed)\n")
    print("| Scale | Rows (b / ts / env / coh) | Parquet MB | Variant | finalize ms (rounds) | min–max | publish ms P95 | validate ms | end-to-end ms | finalize CPU s | peak RSS MiB (before → peak) | generation MB | peak extra disk MB | foreign cores |")
    print("|---|---|---:|---|---|---|---:|---:|---:|---:|---|---:|---:|---|")
    for scale, res in g["scales"].items():
        fx = res["fixture"]
        rows = fx["rows"]
        for v in VARIANTS:
            meds = _rounds(res, v, "finalize_ms")
            if not meds:
                continue
            pool = _pooled(res, v, "finalize_ms")
            pub = _pooled(res, v, "publish_ms")
            val = _pooled(res, v, "validate_ms")
            e2e = _pooled(res, v, "end_to_end_ms")
            cpu = _pooled(res, v, "finalize_cpu_s")
            rss = _pooled(res, v, "finalize_peak_rss_mib")
            before = _pooled(res, v, "rss_before_finalize_mib")
            gen = _pooled(res, v, "generation_bytes")
            peak = _pooled(res, v, "disk_peak_during_finalize_bytes")
            fc = [r[v]["host"]["foreign_cores"] for r in res["rounds"] if v in r]
            p95 = sorted(pub)[max(0, int(len(pub) * 0.95) - 1)] if len(pub) >= 20 else None
            print(f"| {scale}× | {rows['buildings']:,} / {rows['subsidence']:,} / {rows['env_index']:,} / {rows['coh_series']:,} "
                  f"| {fx['parquet_bytes'] / 1e6:.0f} | {v} | **{f(statistics.median(meds))}** ({' / '.join(f(m) for m in meds)}) "
                  f"| {f(min(pool))}–{f(max(pool))} | {f(p95, 1) if p95 else (f(statistics.median(pub), 1) + ' (median)' if pub else '—')} "
                  f"| {f(statistics.median(val)) if val else '—'} | {f(statistics.median(e2e))} | {f(statistics.median(cpu), 2)} "
                  f"| {f(statistics.median(before))} → {f(max(rss))} | {statistics.median(gen) / 1e6:.1f} | "
                  f"{(max(peak) - statistics.median(gen)) / 1e6:.2f} | {' / '.join(str(x) for x in fc)} |")
    print()
    print("### Stages of `new` finalize (median ms over all measured repetitions)\n")
    keys = ["finalize.parquet_validation_ms", "finalize.engine_ms", "finalize.database_build_ms",
            "finalize.database_validation_ms", "finalize.checksum_wait_ms", "finalize.manifest_ms",
            "finalize.verification_ms", "finalize.finalization_ms", "finalize.total_ms",
            "finalize.checksum_busy_ms", "finalize.verification_checksum_ms", "geoparquet_ms", "prep_ms", "publish_ms"]
    print("| Scale | " + " | ".join(k.replace("finalize.", "").replace("_ms", "") for k in keys) + " |")
    print("|---|" + "---:|" * len(keys))
    for scale, res in g["scales"].items():
        print(f"| {scale}× | " + " | ".join(f(statistics.median(_pooled(res, 'new', k)), 1) if _pooled(res, 'new', k) else "—"
                                              for k in keys) + " |")
    print()
    print("### Stages of `base` (7d30e6f) finalize (median ms)\n")
    keys = ["finalize.parquet_validation_ms", "finalize.database_build_ms", "finalize.manifest_ms",
            "finalize.generation_validation_ms", "finalize.total_ms", "geoparquet_ms", "publish_ms"]
    print("| Scale | " + " | ".join(k.replace("finalize.", "").replace("_ms", "") for k in keys) + " |")
    print("|---|" + "---:|" * len(keys))
    for scale, res in g["scales"].items():
        print(f"| {scale}× | " + " | ".join(f(statistics.median(_pooled(res, 'base', k)), 1) if _pooled(res, 'base', k) else "—"
                                              for k in keys) + " |")
    print()


def api(d: Path):
    a = _load(d, "api.json")
    if not a:
        return
    print("## API cold start and sequential endpoint latency per scale\n")
    print("| Scale | Variant | cold start ms median (rounds) | import / lifespan ms | peak RSS MiB median (max) | CPU s | bundle MB |")
    print("|---|---|---|---|---|---:|---:|")
    for scale, res in a["scales"].items():
        for v in VARIANTS:
            rs = [r[v] for r in res["rounds"] if v in r and "cold_start" in r[v]]
            if not rs:
                err = [r[v].get("error", "")[-200:] for r in res["rounds"] if v in r and "error" in r[v]]
                if err:
                    print(f"| {scale}× | {v} | FAILED: {err[0]!r} | | | | |")
                continue
            meds = [r["cold_start"]["startup_ms"]["median"] for r in rs]
            pool = sum((r["samples"]["startup_ms"] for r in rs), [])
            rss = sum((r["samples"]["peak_rss_mib"] for r in rs), [])
            imp = sum((r["samples"]["import_ms"] for r in rs), [])
            life = sum((r["samples"]["lifespan_ms"] for r in rs), [])
            cpu = sum((r["samples"]["cpu_s"] for r in rs), [])
            size = rs[0]["samples"]["bundle_bytes"][0]
            print(f"| {scale}× | {v} | **{f(statistics.median(meds))}** ({' / '.join(f(m) for m in meds)}; n={len(pool)}) "
                  f"| {f(statistics.median(imp))} / {f(statistics.median(life))} | {f(statistics.median(rss))} ({f(max(rss))}) "
                  f"| {f(statistics.median(cpu), 2)} | {size / 1e6:.1f} |")
    print()
    print("| Scale | Variant | " + " | ".join(("dataset_metadata", "aois", "bundle", "buildings_bbox", "buildings_at_date",
                                              "timeseries", "risk_summary")) + " | server RSS MiB |")
    print("|---|---|" + "---|" * 8)
    for scale, res in a["scales"].items():
        for v in VARIANTS:
            eps = [r[v]["endpoints"] for r in res["rounds"] if v in r and "endpoints" in r[v]]
            if not eps:
                continue
            cells = []
            for name in ("dataset_metadata", "aois", "bundle", "buildings_bbox", "buildings_at_date", "timeseries", "risk_summary"):
                p50 = statistics.median(e[name].get("p50", e[name]["median"]) for e in eps)
                p95 = statistics.median(e[name].get("p95", e[name]["max"]) for e in eps)
                errs = sum(e[name]["errors"] for e in eps)
                cells.append(f"{p50:.1f} / {p95:.1f}" + (f" ⚠{errs}" if errs else ""))
            print(f"| {scale}× | {v} | " + " | ".join(cells) + f" | {f(statistics.median(e['server_rss_mib_after'] for e in eps))} |")
    print()


def load(d: Path):
    for v in ("new", "base", "orig"):
        L = _load(d, f"load-{v}.json")
        if not L:
            continue
        print(f"## Load — {v} ({L['workers']} workers; ready after {L.get('server_ready_s')} s)\n")
        print("| Phase | c | target rps | requests | duration s | achieved rps | P50 / P95 / P99 ms | errors | 503 shed | statuses | server RSS MiB start → end (peak), slope MiB/min | server cores median / max | CPU ms / req | client cores | foreign cores | fds max | TCP max |")
        print("|---|---:|---:|---:|---:|---:|---|---:|---:|---|---|---|---:|---:|---:|---:|---:|")
        for ph in L["phases"]:
            a = ph["aggregate_ms"]
            r = ph["resources"]
            rs = r["server_rss_mib"]
            print(f"| {ph['label']} | {ph['concurrency']} | {ph.get('target_rps') or '—'} | {ph['requests']:,} | {ph['duration_s']} "
                  f"| {ph['throughput_rps']} | {f(a.get('p50'), 1)} / {f(a.get('p95'), 1)} / {f(a.get('p99'), 1)} "
                  f"| {ph['unexpected_errors']} | {ph['shed_503']} | {ph['status']} | {rs['start']} → {rs['end']} ({rs['peak']}), {rs['slope_mib_per_min']} "
                  f"| {r['server_cores'].get('median')} / {r['server_cores'].get('max')} | {r['server_cpu_ms_per_request']} "
                  f"| {r['client_cores'].get('median')} | {r['foreign_cores'].get('median')} | {r['fds_max']} | {r['tcp_established_max']} |")
        print()
        for ph in L["phases"]:
            print(f"**{v} / {ph['label']}** per endpoint (P50 / P95 / P99 ms, share):")
            print(", ".join(f"{k} {f(e.get('p50', e.get('median')), 1)} / {f(e.get('p95'), 1)} / {f(e.get('p99'), 1)} "
                            f"({e['share'] * 100:.1f} %{', ⚠ ' + str(e['errors']) + ' err' if e['errors'] else ''}{', ' + str(e['shed']) + ' shed' if e['shed'] else ''})"
                            for k, e in ph["endpoints"].items()))
            if ph["error_categories"]:
                print(f"errors: {ph['error_categories']}")
            print()


def main() -> int:
    d = Path(sys.argv[1])
    generation(d)
    api(d)
    load(d)
    return 0


if __name__ == "__main__":
    sys.exit(main())
