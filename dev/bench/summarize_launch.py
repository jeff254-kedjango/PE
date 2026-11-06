#!/usr/bin/env python3
"""Tables for dev/bench/RESULTS.md from dev/bench/results/launch/*.json (product_bench.py output).

Rounds of the same (label prefix, journey, concurrency) are combined: the MEDIAN of the per-round
values is reported, with the min–max of throughput across rounds as the spread. A phase that was
still flagged contaminated after its retries is marked "*".

    weespas/.venv/bin/python dev/bench/summarize_launch.py journeys --prefix hist- --trees 5653671,fe38240,82f980a
    weespas/.venv/bin/python dev/bench/summarize_launch.py journeys --prefix full- --trees 82f980a,opt4-authority-autocommit
    weespas/.venv/bin/python dev/bench/summarize_launch.py capacity --files ramp-x1.json,...
"""
from __future__ import annotations

import argparse
import glob
import json
import statistics
from pathlib import Path

DIR = Path(__file__).resolve().parent / "results" / "launch"


def _med(vals):
    vals = [v for v in vals if v is not None]
    return round(statistics.median(vals), 1) if vals else None


def load(prefix: str, tree: str) -> list[dict]:
    files = sorted(glob.glob(str(DIR / f"{prefix}{tree}-r*.json"))) or sorted(glob.glob(str(DIR / f"{prefix}{tree}.json")))
    return [json.loads(Path(f).read_text()) for f in files]


def journey_table(prefix: str, trees: list[str], journeys: list[str] | None, metric_cols: str) -> str:
    runs = {t: load(prefix, t) for t in trees}
    keys: list[str] = []
    for t in trees:
        for run in runs[t]:
            for k in run["phases"]:
                if k.startswith("journey/") and k not in keys:
                    keys.append(k)
    if journeys:
        keys = [k for k in keys if k.split("/")[1] in journeys]
    head = "| journey | c | " + " | ".join(
        f"{t} rps (min–max) · server p50/p95/p99 · authz p50" for t in trees) + " |"
    lines = [f"rounds: " + ", ".join(f"{t}={len(runs[t])}" for t in trees), "", head,
             "|" + "---|" * (2 + len(trees))]
    for k in keys:
        _, name, conc = k.split("/")
        cells = []
        for t in trees:
            ph = [r["phases"][k] for r in runs[t] if k in r["phases"]]
            if not ph:
                cells.append("—")
                continue
            rps = [p["rps"] for p in ph]
            s = lambda q: _med([p["server_ms"][q] for p in ph])
            az = _med([(p.get("authz_ms") or {}).get("p50") for p in ph])
            errs = sum(p["error_5xx_or_transport"] for p in ph)
            flag = "*" if any(p["resources"].get("contaminated") for p in ph) else ""
            other = sorted({k2 for p in ph for k2 in p["status"] if k2 not in ("200", "201", "304")})
            note = f" ⚠{errs} 5xx" if errs else ""
            note += f" (also {','.join(other)})" if other and not errs else ""
            cells.append(f"{_med(rps)} ({min(rps)}–{max(rps)}) · {s('p50')}/{s('p95')}/{s('p99')}"
                         f"{' · ' + str(az) if az is not None else ''}{flag}{note}")
        lines.append(f"| {name} | {conc[1:]} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def resource_table(prefix: str, trees: list[str], journeys: list[str]) -> str:
    """Per-request attribution + CPU per request per component (median of rounds)."""
    lines = ["| tree | journey | c | stmts/req | db ms/req | pool checkouts | Weespas xacts/req | "
             "CPU ms/req: weespas · authority · commerce · insar · pg_auth · pg_app · loadgen | peak PG conns (W/C) | foreign cores |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for t in trees:
        runs = load(prefix, t)
        for name in journeys:
            for conc in ("1", "16", "64"):
                k = f"journey/{name}/c{conc}"
                ph = [r["phases"][k] for r in runs if k in r["phases"]]
                if not ph:
                    continue
                pr = lambda f: _med([p["per_request"][f] for p in ph])
                xw = _med([(p.get("db_xacts_per_request") or {}).get("weespas") for p in ph])

                def cpu(comp):
                    v = []
                    for p in ph:
                        c = p["resources"]["cpu_cores"].get(comp)
                        if c is not None and p["rps"]:
                            v.append(c / p["rps"] * 1000)
                    return _med(v)
                cpus = " · ".join(str(cpu(c)) for c in ("weespas", "authority", "commerce", "insar",
                                                        "pg_auth", "pg_app", "loadgen"))
                conns = (_med([p["resources"]["pg_connections"]["weespas"]["peak"] for p in ph]),
                         _med([p["resources"]["pg_connections"]["commerce"]["peak"] for p in ph]))
                fc = _med([p["resources"]["foreign_cores"] for p in ph])
                lines.append(f"| {t} | {name} | {conc} | {pr('db_statements')} | {pr('db_ms')} | "
                             f"{pr('pool_checkouts')} | {xw} | {cpus} | {conns[0]}/{conns[1]} | {fc} |")
    return "\n".join(lines)


def capacity_table(files: list[str]) -> str:
    lines = ["| run | phase | offered rps | served rps (ratio) | server p50/p95/p99 ms | client p99 ms | "
             "5xx/transport | host CPU cores (of 8) | per component cores | PG conns peak W/C | probes / violations |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for f in files:
        run = json.loads((DIR / f).read_text())
        for k, p in run["phases"].items():
            if k == "outage":
                continue
            r = p["resources"]
            comps = ", ".join(f"{c} {v}" for c, v in r["cpu_cores"].items() if v and v >= 0.05)
            pr = p.get("revocation_probes") or {}
            probes = f"{pr.get('probes')} / {len(pr.get('violations', []))}" if pr else "—"
            lines.append(
                f"| {run['label']} | {k} | {p.get('offered_rps')} | {p['rps']} ({p.get('achieved_ratio')}) | "
                f"{p['server_ms']['p50']}/{p['server_ms']['p95']}/{p['server_ms']['p99']} | {p['client_ms']['p99']} | "
                f"{p['error_5xx_or_transport']} | {r['host_busy_cores']}{'*' if r.get('contaminated') else ''} | "
                f"{comps} | {r['pg_connections']['weespas']['peak']}/{r['pg_connections']['commerce']['peak']} | {probes} |")
    return "\n".join(lines)


def _goodput(p: dict, seconds: float | None = None) -> float | None:
    ok = sum(v for k, v in p["status"].items() if k.isdigit() and int(k) < 500)
    secs = seconds or (p["requests"] / p["rps"] if p.get("rps") else None)
    return round(ok / secs, 1) if secs else None


def scenario_table(files: list[str]) -> str:
    """Open-loop phases: offered vs served-OK (goodput), the ordinary class against the premium
    targets, each expensive class against its budget, shed vs unexpected 5xx, revocation probes."""
    lines = ["| run | phase | offered rps | goodput rps (2xx–4xx) | ordinary server p50/p95/p99 ms | expensive p95 ms | "
             "503 (shed / fail-closed) | other 5xx + transport | dropped by load generator | host CPU (of 8) | probes / violations | SLO met |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for f in files:
        run = json.loads((DIR / f).read_text())
        for k, p in run["phases"].items():
            if k == "outage" or "offered_rps" not in p:
                continue
            secs = p["requests"] / p["rps"] if p.get("rps") else None
            bc = p.get("by_class") or {}
            o = (bc.get("ordinary") or p)["server_ms"]
            exp = "; ".join(f"{c.split(' (')[0]} {v['server_ms']['p95']}" for c, v in bc.items() if c != "ordinary") or "—"
            shed = 0
            other = 0
            dropped = 0
            for n, j in (p.get("by_journey") or {}).items():
                for code, cnt in j["status"].items():
                    if code == "503":
                        shed += cnt                  # 503 = shed OR fail-closed (both refuse; neither admits)
                    elif code == "Dropped":
                        dropped += cnt               # never sent: the load generator's own in-flight cap
                    elif not code.isdigit() or int(code) >= 500:
                        other += cnt
            pr = p.get("revocation_probes") or {}
            probes = f"{pr.get('probes')} / {len(pr.get('violations', []))}" if pr else "—"
            met = all((p.get("slo") or {}).values()) if p.get("slo") else None
            lines.append(f"| {run['label']} | {k.split('/')[-1]} | {p['offered_rps']} | {_goodput(p, secs)} | "
                         f"{o['p50']}/{o['p95']}/{o['p99']} | {exp} | {shed} | {other} | {dropped} | "
                         f"{p['resources']['host_busy_cores']} | {probes} | {met} |")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["journeys", "resources", "capacity", "scenarios"])
    ap.add_argument("--prefix", default="hist-")
    ap.add_argument("--trees", default="5653671,fe38240,82f980a")
    ap.add_argument("--journeys", default="")
    ap.add_argument("--files", default="")
    a = ap.parse_args()
    trees = a.trees.split(",")
    js = a.journeys.split(",") if a.journeys else None
    if a.kind == "journeys":
        print(journey_table(a.prefix, trees, js, ""))
    elif a.kind == "resources":
        print(resource_table(a.prefix, trees, js or []))
    elif a.kind == "scenarios":
        print(scenario_table(a.files.split(",")))
    else:
        print(capacity_table(a.files.split(",")))


if __name__ == "__main__":
    main()
