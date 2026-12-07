"""InSAR API concurrent-load benchmark: request-volume, sustained and elevated phases.

    InSAR venv, from the repository root:
    python dev/bench/insar_load_bench.py --tree BACKEND --variant new --data DATA_DIR --workers 2 \
        --phase requests:3000:16 --phase sustained:300s:16 --phase elevated:600s:32 --out FILE
    (--data -  for the orig tree, which serves its fixed data/demo.duckdb)

Server   uvicorn, `--workers` processes (the launch report's InSAR shape is 2), no access log,
         development mode: no auth, so no session-authority call and no rate limiting — this measures
         the InSAR endpoints themselves, NOT the whole platform (dev/bench/RESULTS.md §§9–12 are the
         whole-platform numbers). Admission control on, at its defaults (12 in flight / worker,
         250 ms wait): its 503s are counted as controlled overload, never as errors.
Load     NORMAL = the documented launch-peak InSAR rate: 72 req/s whole-platform design peak
         (RESULTS.md "Nationwide workload model") × InSAR's 13.2 / 51.2 share of its mix = 18.6 req/s,
         offered by 16 virtual users (the launch campaign's steady-state concurrency) with exponential
         think times; ELEVATED = 32 users at 2× that rate (37.1 req/s, the model's "2× peak").
         Unpaced phases (no think time) measure the maximum sustainable throughput.
Clients  C virtual users spread over P processes (asyncio + httpx, one keep-alive connection
         each); each picks its next request from the InSAR journey mix of the launch
         campaign (product_bench.py weights) plus the dataset-metadata endpoint:
           buildings in a viewport 6 · one building's time series 3 · AOI list 1 · viewport at a past
           date 1 · risk summary 1 · dataset metadata (/health/dataset) 1 · bundle 0.6 ·
           bundle revalidation (If-None-Match → 304) 0.6
         Viewports and building ids: the three AOIs of the launch campaign (huruma, kilimani,
         mombasa); bundles over all five AOIs.
Warm-up  `--warmup` requests of the mix at the first phase's concurrency, discarded; the expected
         bundle bytes / ETag per AOI are taken before it.
Checked  every response: status; bundles byte-identical to the expected payload and from the
         expected generation (X-Dataset-Generation); 304 on revalidation; JSON shape (AOI count,
         24-point series, …); /health/dataset names the expected, ready generation.
Sampled  every second: RSS, CPU and open fds of every server process, established connections on
         the port, client CPU, and CPU used by anything else on the host.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import multiprocessing as mp
import os
import random
import subprocess  # nosec B404  # starts the app under test with fixed argv
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import insar_bench_common as common  # noqa: E402

AOIS = ("huruma", "kileleshwa", "kilimani", "mombasa", "south_c")
VIEW = {"huruma": ((36.870, -1.250, 36.876, -1.244), 100000, 1500),
        "kilimani": ((36.784, -1.293, 36.790, -1.287), 100000, 1200),
        "mombasa": ((39.664, -4.064, 39.670, -4.058), 200000, 1100)}
MIX = [("buildings", 6), ("timeseries", 3), ("aois", 1), ("buildings_at_date", 1), ("risk_summary", 1),
       ("dataset_metadata", 1), ("bundle", 0.6), ("bundle_304", 0.6)]


def _request(name, rng, ctx):
    aoi = rng.choice(list(VIEW))
    (x0, y0, x1, y1), bid, nb = VIEW[aoi]
    if name == "buildings":
        return f"/buildings?aoi={aoi}&minlon={x0}&minlat={y0}&maxlon={x1}&maxlat={y1}", {}, aoi
    if name == "buildings_at_date":
        return f"/buildings/at-date?aoi={aoi}&minlon={x0}&minlat={y0}&maxlon={x1}&maxlat={y1}&obs_date=2025-06-01", {}, aoi
    if name == "timeseries":
        return f"/buildings/{bid + rng.randrange(nb)}/timeseries?aoi={aoi}", {}, aoi
    if name == "aois":
        return "/aois", {}, None
    if name == "risk_summary":
        return f"/risk-summary?aoi={aoi}", {}, aoi
    if name == "dataset_metadata":
        return ctx["meta_url"], {}, None
    code = rng.choice(AOIS)
    if name == "bundle":
        return f"/aoi/{code}/bundle", {}, code
    return f"/aoi/{code}/bundle", {"If-None-Match": ctx["etags"][code]}, code


def _check(name, r, ctx, aoi) -> str | None:
    """None when correct, else an error category."""
    if r.status_code == 503 and b"overloaded" in r.content:
        return "shed"
    if name == "bundle_304":
        return None if r.status_code == 304 else f"status {r.status_code}"
    if r.status_code != 200:
        return f"status {r.status_code}"
    if name == "bundle":
        if hashlib.sha256(r.content).hexdigest() != ctx["bundles"][aoi]:
            return "bundle bytes differ"
        if ctx["generation"] and r.headers.get("x-dataset-generation") != ctx["generation"]:
            return "bundle generation differs"
        return None
    try:
        body = r.json()
    except ValueError:
        return "invalid JSON"
    if name == "aois" and len(body) != len(AOIS):
        return "AOI list wrong"
    if name == "timeseries" and len(body.get("series", [])) != 24:
        return "series length wrong"
    if name in ("buildings", "buildings_at_date") and not isinstance(body, list):
        return "buildings not a list"
    if name == "risk_summary" and not body.get("n_buildings"):
        return "risk summary empty"
    if name == "dataset_metadata" and ctx["generation"] and (
            body.get("dataset", body).get("loaded_generation_id") != ctx["generation"]):
        return "dataset generation differs"
    return None


def _client_proc(base, ctx, conc, total, deadline, seed, out_path, rate=None):
    import httpx

    async def run():
        names = [n for n, _ in MIX]
        weights = [w for _, w in MIX]
        rng = random.Random(seed)  # nosec B311  # a reproducible request mix, not a secret
        recs = []
        remaining = [total]
        t_base = time.time()

        # Paced (rate = this process's target req/s): each virtual user waits an exponential think
        # time (mean conc/rate) after its previous request was SCHEDULED; a late response delays
        # only that user's next request (closed loop, no catch-up burst). Unpaced: back to back.
        mean_gap = conc / rate if rate else 0.0

        async def worker(c):
            next_at = time.monotonic() + (rng.random() * mean_gap)
            while True:
                if mean_gap:
                    await asyncio.sleep(max(0.0, next_at - time.monotonic()))
                    next_at = max(next_at, time.monotonic() - mean_gap) + rng.expovariate(1.0 / mean_gap)
                if total is not None:
                    if remaining[0] <= 0:
                        return
                    remaining[0] -= 1
                elif time.time() >= deadline:
                    return
                name = rng.choices(names, weights)[0]
                url, headers, aoi = _request(name, rng, ctx)
                t0 = time.perf_counter()
                try:
                    r = await c.get(url, headers=headers)
                    err = _check(name, r, ctx, aoi)
                    status = r.status_code
                except Exception as e:  # noqa: BLE001 — every failure is recorded, by type
                    err, status = f"exception {type(e).__name__}", 0
                recs.append((round(time.time() - t_base, 3), name, status, round((time.perf_counter() - t0) * 1000, 3), err))
        limits = httpx.Limits(max_connections=conc, max_keepalive_connections=conc)
        async with httpx.AsyncClient(base_url=base, timeout=60, limits=limits) as c:
            await asyncio.gather(*(worker(c) for _ in range(conc)))
        return t_base, recs
    t_base, recs = asyncio.run(run())
    Path(out_path).write_text(json.dumps({"t_base": t_base, "recs": recs,
                                          "cpu_s": common.self_cpu()}))


class Sampler(threading.Thread):
    def __init__(self, root, port, client_pids):
        super().__init__(daemon=True)
        self.root, self.port, self.client_pids, self.rows = root, port, client_pids, []
        self.stop_ev = threading.Event()

    def run(self):
        prev, prev_host, prev_t = {}, common.host_busy_seconds(), time.monotonic()
        while not self.stop_ev.wait(1.0):
            pids = common.process_tree(self.root)
            now, host = time.monotonic(), common.host_busy_seconds()
            cpu = {p: common.pid_cpu_seconds(p) for p in pids}
            ccpu = sum(common.pid_cpu_seconds(p) for p in self.client_pids())
            dt = now - prev_t
            srv = sum(cpu[p] - prev.get(p, cpu[p]) for p in pids) / dt
            cl = (ccpu - prev.get("clients", ccpu)) / dt
            sm = {p: common.smaps(p) or {} for p in pids}
            rss = {p: v.get("Rss", 0) / 1024 for p, v in sm.items()}
            pss = {p: v.get("Pss", 0) / 1024 for p, v in sm.items()}
            self.rows.append({"t": round(time.time(), 1),
                              "server_pss_mib": round(sum(pss.values()), 1),          # unique memory of the tree
                              "server_rss_mib": round(sum(rss.values()), 1),          # NOT unique (shared pages)
                              "server_pss_anon_mib": round(sum(v.get("Pss_Anon", 0) for v in sm.values()) / 1024, 1),
                              "server_swap_mib": round(sum(v.get("Swap", 0) for v in sm.values()) / 1024, 1),
                              "processes": len(pids),
                              "worker_pss_mib": sorted(round(v, 1) for p, v in pss.items() if p != self.root),
                              "worker_rss_mib": sorted(round(v, 1) for p, v in rss.items() if p != self.root),
                              "server_cores": round(srv, 2), "client_cores": round(cl, 2),
                              "foreign_cores": round(max(0.0, (host - prev_host) / dt - srv - cl), 2),
                              "fds": sum(common.open_fds(p) for p in pids),
                              "tcp_established": common.tcp_established(self.port),
                              "threads": sum(common.proc_status(p).get("Threads", 0) for p in pids)})
            prev = {**cpu, "clients": ccpu}
            prev_host, prev_t = host, now


def _slope_mib_per_min(rows, key="server_pss_mib"):
    rows = rows[len(rows) // 10:]
    if len(rows) < 3:
        return None
    t0 = rows[0]["t"]
    xs = [(r["t"] - t0) / 60 for r in rows]
    ys = [r[key] for r in rows]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den, 3) if den else None


def run_phase(base, ctx, port, server_pid, label, conc, total, seconds, procs, work: Path, rate=None) -> dict:
    n = max(1, min(procs, conc))
    split = [conc // n + (1 if i < conc % n else 0) for i in range(n)]
    tot = [None] * n if total is None else [total // n + (1 if i < total % n else 0) for i in range(n)]
    deadline = time.time() + seconds if seconds else None
    outs = [work / f"{label}-{i}.json" for i in range(n)]
    ps = [mp.get_context("spawn").Process(target=_client_proc, args=(base, ctx, split[i], tot[i], deadline,
                                                                       hash((label, i)) & 0xffff, str(outs[i]),
                                                                       rate * split[i] / conc if rate else None))
          for i in range(n)]
    sampler = Sampler(server_pid, port, lambda: [p.pid for p in ps if p.pid])
    t0 = time.time()
    sampler.start()
    for p in ps:
        p.start()
    for p in ps:
        p.join()
    wall = time.time() - t0
    sampler.stop_ev.set()
    sampler.join()
    recs, client_cpu = [], 0.0
    for o in outs:
        d = json.loads(o.read_text())
        client_cpu += d["cpu_s"]
        recs += [(d["t_base"] + r[0], *r[1:]) for r in d["recs"]]
    status: dict = {}
    errors: dict = {}
    per: dict = {}
    ok_lat = []
    for _, name, st, ms, err in recs:
        status[str(st)] = status.get(str(st), 0) + 1
        if err == "shed":
            per.setdefault(name, {"lat": [], "shed": 0, "errors": 0})["shed"] += 1
            continue
        if err:
            errors[err] = errors.get(err, 0) + 1
            per.setdefault(name, {"lat": [], "shed": 0, "errors": 0})["errors"] += 1
            continue
        per.setdefault(name, {"lat": [], "shed": 0, "errors": 0})["lat"].append(ms)
        ok_lat.append(ms)
    rows = sampler.rows
    srv_cpu_s = sum(r["server_cores"] for r in rows)                       # 1 s samples
    shed = sum(v["shed"] for v in per.values())
    res = {
        "label": label, "concurrency": conc, "target_rps": rate, "client_processes": n, "requests": len(recs),
        "duration_s": round(wall, 1), "throughput_rps": round(len(recs) / wall, 1),
        "goodput_rps": round(len(ok_lat) / wall, 1), "status": status, "shed_503": shed,
        "unexpected_errors": sum(errors.values()), "error_categories": errors,
        "error_rate": round(sum(errors.values()) / max(1, len(recs)), 6),
        "aggregate_ms": common.summ(ok_lat),
        "endpoints": {k: {**common.summ(v["lat"]), "shed": v["shed"], "errors": v["errors"],
                          "share": round((len(v["lat"]) + v["shed"] + v["errors"]) / max(1, len(recs)), 3)}
                      for k, v in sorted(per.items())},
        "offered_rps": rate, "achieved_rps": round(len(recs) / wall, 2),
        "sustained": (None if not rate else len(recs) / wall >= 0.95 * rate),
        "resources": {
            "server_pss_mib": {"start": rows[0]["server_pss_mib"] if rows else None,
                               "end": rows[-1]["server_pss_mib"] if rows else None,
                               "peak": max((r["server_pss_mib"] for r in rows), default=None),
                               "median": common.summ([r["server_pss_mib"] for r in rows]).get("median"),
                               "first_minute_median": common.summ([r["server_pss_mib"] for r in rows[:60]]).get("median"),
                               "last_minute_median": common.summ([r["server_pss_mib"] for r in rows[-60:]]).get("median"),
                               "slope_mib_per_min": _slope_mib_per_min(rows)},
            "server_rss_sum_mib_not_unique": {"peak": max((r["server_rss_mib"] for r in rows), default=None)},
            "server_swap_mib_peak": max((r["server_swap_mib"] for r in rows), default=None),
            "worker_pss_mib_peak": max((max(r["worker_pss_mib"] or [0]) for r in rows), default=None),
            "worker_rss_mib_peak": max((max(r["worker_rss_mib"] or [0]) for r in rows), default=None),
            "server_cores": common.summ([r["server_cores"] for r in rows]),
            "server_cpu_ms_per_request": round(srv_cpu_s * 1000 / max(1, len(recs)), 2),
            "client_cores": common.summ([r["client_cores"] for r in rows]),
            "client_cpu_s": round(client_cpu, 1),
            "foreign_cores": common.summ([r["foreign_cores"] for r in rows]),
            "fds_max": max((r["fds"] for r in rows), default=None),
            "tcp_established_max": max((r["tcp_established"] for r in rows), default=None),
            "threads_max": max((r["threads"] for r in rows), default=None),
        },
        "samples": rows,
    }
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", type=Path, required=True)
    ap.add_argument("--variant", required=True)
    ap.add_argument("--data", required=True, help="INSAR_DATA_DIR, or - (orig: its data/demo.duckdb)")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--client-procs", type=int, default=2)
    ap.add_argument("--warmup", type=int, default=300)
    ap.add_argument("--phase", action="append", required=True,
                    help="label:N|Ns:concurrency[:rate] — N requests or N seconds; rate = paced total req/s")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    import httpx
    fds, waited = common.host_lock()
    port = common.free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("INSAR_", "REDIS"))}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "INSAR_ENV": "development"})
    if a.data != "-":
        env["INSAR_DATA_DIR"] = a.data
    out = {"argv": sys.argv, "variant": a.variant, "tree": str(a.tree), "workers": a.workers, "env": common.env_record(),
           "lock_wait_s": waited, "foreign_cores_before": common.wait_quiet(), "phases": []}
    work = Path(os.environ.get("BENCH_WORK") or tempfile.gettempdir()) / f"insar-load-{os.getpid()}"
    work.mkdir(parents=True, exist_ok=True)
    t_start = time.monotonic()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--workers",  # nosec B603  # this interpreter running uvicorn; port from the kernel, workers is an argparse int, no shell
                             str(a.workers), "--no-access-log", "--log-level", "warning"], cwd=a.tree, env=env,
                            stdout=subprocess.DEVNULL, stderr=open(work / "server.err", "w"))
    base = f"http://127.0.0.1:{port}"
    try:
        meta = "/health/dataset" if a.variant != "orig" else "/health"
        for _ in range(6000):
            try:
                r = httpx.get(base + "/health", timeout=1)
                if r.status_code == 200 and (a.variant == "orig" or httpx.get(base + meta).json().get("data_ready")):
                    break
            except (httpx.HTTPError, ValueError):
                pass
            time.sleep(0.1)
        else:
            raise SystemExit("server did not start: " + (work / "server.err").read_text()[-2000:])
        out["server_ready_s"] = round(time.monotonic() - t_start, 2)
        gen = None if a.variant == "orig" else httpx.get(base + meta).json()["loaded_generation_id"]
        bundles, etags = {}, {}
        for code in AOIS:
            for _ in range(2 * a.workers):                  # every worker must serve the same bytes
                r = httpx.get(f"{base}/aoi/{code}/bundle", timeout=60)
                h = hashlib.sha256(r.content).hexdigest()
                if bundles.setdefault(code, h) != h:
                    raise SystemExit(f"workers serve different {code} bundles")
                etags[code] = r.headers["etag"]
        ctx = {"bundles": bundles, "etags": etags, "generation": gen, "meta_url": meta}
        out["expected"] = {"generation": gen, "bundle_sha256": bundles}
        first = a.phase[0].split(":")
        out["warmup"] = run_phase(base, ctx, port, proc.pid, "warmup", int(first[2]), a.warmup, None,
                                  a.client_procs, work, float(first[3]) if len(first) > 3 else None)
        out["warmup"].pop("samples")
        for spec in a.phase:
            label, amount, conc, *rest = spec.split(":")
            rate = float(rest[0]) if rest else None
            print(f"[load] {a.variant} {label} {amount} at c{conc}" + (f", paced to {rate} req/s" if rate else ", unpaced")
                  + " …", flush=True)
            seconds = float(amount[:-1]) if amount.endswith("s") else None
            res = run_phase(base, ctx, port, proc.pid, label, int(conc), None if seconds else int(amount), seconds,
                            a.client_procs, work, rate)
            agg = res["aggregate_ms"]
            print(f"    {res['requests']} req, {res['throughput_rps']} rps, p50/95/99 {agg.get('p50')}/"
                  f"{agg.get('p95')}/{agg.get('p99')} ms, errors {res['unexpected_errors']}, shed {res['shed_503']}, "
                  f"offered {rate} achieved {res['achieved_rps']}, PSS {res['resources']['server_pss_mib']}", flush=True)
            out["phases"].append(res)
            a.out.write_text(json.dumps(out, indent=1))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
        for fd in fds:
            fd.close()
    a.out.write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
