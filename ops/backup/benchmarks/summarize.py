"""Acceptance summary of the disaster-recovery benchmark results (dr_bench.py output).

    python -m PE.ops.backup.benchmarks.summarize docs/production-readiness/disaster-recovery

Reads environment.json, w{1,2,3}-media.json, w{1,2,3}-drills.json, dbonly-regression.json (whichever
exist), computes every ratio the acceptance criteria name — against the thresholds as written, never
adjusted — and writes acceptance-summary.json next to them. A missing or failed input is NOT VERIFIED.
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

MiB, GiB = 1 << 20, 1 << 30


def load(d: Path, name: str):
    p = d / name
    if not p.exists():
        return None
    j = json.loads(p.read_text())
    return j


def verdict(ok: bool | None) -> str:
    return "NOT VERIFIED" if ok is None else ("PASS" if ok else "FAIL")


def main(argv=None) -> int:
    d = Path((argv or sys.argv[1:])[0])
    out: dict = {"criteria": [], "workloads": {}}
    crit = out["criteria"]

    def add(cid, text, measured, threshold, ok, note=""):
        crit.append({"id": cid, "criterion": text, "measured": measured, "threshold": threshold,
                     "status": verdict(ok), **({"note": note} if note else {})})

    mem = {}
    for w in ("W1", "W2", "W3"):
        m = load(d, f"{w.lower()}-media.json")
        if not m or m.get("status") != "PASS":
            for cid in ("backup", "verify", "restore"):
                add(f"{w}-{cid}", f"{w} {cid} throughput", None, None, None,
                    f"no PASS result ({(m or {}).get('status', 'not run')}: {(m or {}).get('error')})")
            continue
        mm = m["media"]
        nr, nc = mm["native_read_sha256"], mm["native_copy_sha256"]
        b, v, r = mm["backup"], mm["verify"], mm["restore"]
        s = {"native_read_sha256_mib_s": nr["median_mib_s"], "native_read_sha256_files_s": nr["median_files_s"],
             "native_copy_sha256_mib_s": nc["median_mib_s"], "native_copy_sha256_files_s": nc["median_files_s"],
             "backup_mib_s": b["median_mib_s"], "backup_files_s": b["median_files_s"], "backup_seconds": b["seconds"],
             "verify_mib_s": v["median_mib_s"], "verify_seconds": v["seconds"],
             "restore_mib_s": r["median_mib_s"], "restore_files_s": r["median_files_s"], "restore_seconds": r["seconds"],
             "peak_rss": {"backup": b["peak_rss_tree_max"], "verify": v["peak_rss_tree_max"],
                          "verify_plus_restore": r["peak_rss_tree_max"]},
             "encrypted_bytes": b["runs"][0]["encrypted_bytes"], "compression_ratio": b["runs"][0]["compression_ratio"],
             "cpu_util": {"backup": statistics.median(x["cpu_util"] for x in b["runs"]),
                          "verify": statistics.median(x["cpu_util"] for x in v["runs"]),
                          "restore": statistics.median(x["cpu_util"] for x in r["runs"])},
             "fixture": {k: mm["fixture"][k] for k in ("files", "total_bytes", "largest_file", "zero_byte_files",
                                                        "unicode_names", "names_with_spaces", "max_depth",
                                                        "histogram", "by_category", "inventory_sha256")},
             "per_pair_ratios": mm.get("per_pair_ratios"),
             "native_interleaved": bool(nr.get("interleaved")),
             "lock": m.get("lock"), "space": m.get("space"),
             "min_free_bytes": m["min_free_bytes"], "initial_free_bytes": m["initial_free_bytes"],
             "reserve_maintained": m["reserve_maintained"], "cleanup_errors": m["cleanup_errors"],
             "allocated": {"fixture": mm.get("fixture_allocated_bytes"), "set": mm.get("set_allocated_bytes"),
                           "restored": r["runs"][0].get("restored_allocated_bytes")}}
        out["workloads"][w] = s
        mem[w] = r["peak_rss_tree_max"]
        rb = b["median_mib_s"] / nr["median_mib_s"]
        rv = v["median_mib_s"] / nr["median_mib_s"]
        rr = r["median_mib_s"] / nc["median_mib_s"]
        add(f"{w}-backup", f"{w}: median backup throughput ≥ 50 % of native read+SHA-256",
            f"{b['median_mib_s']} MiB/s = {rb:.1%} of {nr['median_mib_s']} MiB/s", "≥ 50 %", rb >= 0.5)
        add(f"{w}-verify", f"{w}: median verification throughput ≥ 60 % of native read+SHA-256",
            f"{v['median_mib_s']} MiB/s = {rv:.1%} of {nr['median_mib_s']} MiB/s", "≥ 60 %", rv >= 0.6)
        add(f"{w}-restore", f"{w}: median restoration throughput ≥ 60 % of native copy+SHA-256",
            f"{r['median_mib_s']} MiB/s = {rr:.1%} of {nc['median_mib_s']} MiB/s", "≥ 60 %", rr >= 0.6)
        allok = all(x["verified_ok"] for x in r["runs"])
        add(f"{w}-restore-integrity", f"{w}: every restored file passes per-file verification (all runs)",
            f"{len(r['runs'])} runs, sha256_verified = files in each: {allok}", "100 %", allok)
        if w == "W3":
            rf = r["median_files_s"] / nc["median_files_s"]
            add("W3-files-per-second", "W3: median restore files/s ≥ 60 % of native copy+SHA-256 files/s",
                f"{r['median_files_s']} files/s = {rf:.1%} of {nc['median_files_s']} files/s", "≥ 60 %", rf >= 0.6)
    if "W2" in mem:
        add("W2-rss", "W2: peak process-tree RSS of verify + restore ≤ 256 MiB",
            f"{mem['W2'] / MiB:.1f} MiB", "≤ 256 MiB", mem["W2"] <= 256 * MiB)
    else:
        add("W2-rss", "W2: peak process-tree RSS ≤ 256 MiB", None, "≤ 256 MiB", None, "W2 not measured")
    if "W1" in mem and "W2" in mem:
        delta = mem["W2"] - mem["W1"]
        add("W1-W2-rss-growth", "1 GiB → 5 GiB at 10 000 files: peak RSS growth ≤ 32 MiB",
            f"{delta / MiB:+.1f} MiB ({mem['W1'] / MiB:.1f} → {mem['W2'] / MiB:.1f})", "≤ 32 MiB", delta <= 32 * MiB)
    else:
        add("W1-W2-rss-growth", "peak RSS growth W1 → W2 ≤ 32 MiB", None, "≤ 32 MiB", None, "W1 or W2 not measured")
    drills = {}
    for w in ("W1", "W2", "W3"):
        j = load(d, f"{w.lower()}-drills.json")
        if not j or j.get("status") != "PASS":
            add(f"{w}-drills", f"{w}: 3 functional + 10 performance full drills pass", None, "13/13", None,
                f"{(j or {}).get('status', 'not run')}: {(j or {}).get('error')}")
            continue
        dd = j["drills"]
        runs = dd["drills"]
        ok = [r for r in runs if r["ok"] and r["full_recovery"]
              and r["media_references"]["missing"] == 0 and r["media_references"]["path_escapes"] == 0
              and r["media_references"]["resolved"] == r["media_references"]["local_files_referenced"]
              and r["media_restore"]["sha256_verified"] == r["media_restore"]["expected_files"]]
        fx = dd["fixture"]
        perf = [r for r in runs if r["kind"] == "performance"]
        media_dep = [r["phases"]["media"] for r in perf]
        drills[w] = {"gib": fx["total_bytes"] / GiB, "files": fx["files"], "rto": dd["rto"],
                     "rto_performance": dd["rto_performance_only"], "phase_medians": dd["phase_medians"],
                     "backup_seconds": dd["backup"]["seconds"], "backup_reference_check": dd["backup"]["reference_check"],
                     "references_per_run": runs[0]["media_references"], "min_free_bytes": j["min_free_bytes"],
                     "reserve_maintained": j["reserve_maintained"], "cleanup_errors": j["cleanup_errors"],
                     "media_phase_median": statistics.median(media_dep) if media_dep else None}
        add(f"{w}-drills", f"{w}: 3 functional + 10 performance independent full drills pass (fresh DB + media dir)",
            f"{len(ok)}/{len(runs)} passed", "13/13 (3 consecutive functional)", len(ok) == len(runs) == 13)
    out["drills"] = drills
    # Projection. A straight line through W1 and W2 is not usable: W2 (5 GiB) exceeds this host's page
    # cache and costs more per GiB than W1, so the intercept comes out negative. Conservative model:
    # the DATABASE phases (provision + restore + model + data, medians) as the fixed part, plus the
    # W2 per-GiB rate of everything else for larger-than-memory media at 10 000-file density.
    if "W2" in drills:
        w2 = drills["W2"]
        db_fixed = sum(w2["phase_medians"][k] for k in ("provision", "restore", "model", "data"))
        per_gib = (w2["rto_performance"]["median"] - db_fixed) / w2["gib"]
        out["projection"] = {
            "model": "RTO ≈ database phases (W2 medians) + W2 per-GiB rate × media GiB",
            "database_phases_seconds": round(db_fixed, 1), "per_gib_seconds_w2": round(per_gib, 1),
            "measured_seconds_per_gib": {w: round(v["rto_performance"]["median"] / v["gib"], 1) for w, v in drills.items()},
            "projected_seconds": {f"{g} GiB": round(db_fixed + per_gib * g, 1) for g in (1, 10, 100)},
            "label": "PROJECTION — not measured. Same hardware, synthetic incompressible media at 10 000 files / 5 GiB "
                     "density, linear beyond 5 GiB; the database part is the 657-row-scale fixture plus seeded media "
                     "rows, NOT a production-size database"}

    reg = load(d, "dbonly-regression.json")
    if reg and reg.get("status") == "PASS":
        for op, rr in reg["dbonly"]["results"].items():
            add(f"dbonly-{op}", f"database-only {op}: median regression ≤ 5 % vs 541f829 ({reg['dbonly']['iterations']} "
                                "alternating pairs)",
                f"baseline {rr['baseline']['median']} s, candidate {rr['candidate']['median']} s, "
                f"{rr['median_delta_percent']:+.2f} %", "≤ +5 %", rr["median_delta_percent"] <= 5)
            add(f"dbonly-{op}-p95", f"database-only {op}: P95 comparison", None, "≥ 100 observations", None,
                "fewer than 100 observations per side")
        out["dbonly"] = reg["dbonly"]["results"]
    else:
        for op in ("backup", "verify", "restore"):
            add(f"dbonly-{op}", f"database-only {op}: median regression ≤ 5 %", None, "≤ +5 %", None,
                f"{(reg or {}).get('status', 'not run')}: {(reg or {}).get('error')}")
    (d / "acceptance-summary.json").write_text(json.dumps(out, indent=2))
    for c in crit:
        print(f"{c['status']:13s} {c['id']:22s} {c['measured']}  ({c['threshold']}) {c.get('note', '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
