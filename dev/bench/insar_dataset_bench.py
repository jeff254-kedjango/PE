"""InSAR dataset-generation benchmark: DB build / validation, publication, API cold start, bundles.

    InSAR venv, from the repository root:
    python dev/bench/insar_dataset_bench.py --label before|after [--reps 10] [--out FILE]

The SAME script runs against the code at the baseline (no scripts.datasets module: the existing
`seed_synthetic.build_duckdb` workflow, legacy data/demo.duckdb) and after the milestone (dataset
generations). The data are the backend's current Parquet partitions, read-only; every database it
builds goes to a temporary directory. Nothing in backend/data is modified.

  build      --reps × the database build on the current Parquet. before: build_duckdb() (views +
             per-AOI smoke counts). after: candidate Parquet validation, DuckDB build, and full
             generation validation (incl. SHA-256 of every artifact), each timed separately
  publish    after only: --publish-reps × atomic active-pointer publication alternating between two
             prepared, validated generations (validation excluded: only the pointer swap)
  startup    --reps × cold API start in a fresh process: import app.main + the lifespan (open
             DuckDB, [after: resolve + validate the generation], precompute all bundles); wall time
             and peak RSS (ru_maxrss) of that process
  bundle     uvicorn (1 worker, no access log) on a free port; GET /aoi/{code}/bundle round-robin
             over every AOI: 1 client × 200 requests, then 10 concurrent clients × 1000 requests
             (after 50 warm-up requests). Latency median / P95 / P99, throughput, error count
JSON to stdout (and --out).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import shutil
import socket
import statistics
import subprocess  # nosec B404  # starts the app under test with fixed argv
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "InSAR-Final-main" / "backend"


def _pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    if not xs:
        return float("nan")
    k = max(0, min(len(xs) - 1, int(round(p / 100 * len(xs) + 0.5)) - 1))
    return xs[k]


def _summ(xs: list[float]) -> dict:
    out = {"n": len(xs), "median": round(statistics.median(xs), 3), "min": round(min(xs), 3),
           "max": round(max(xs), 3)}
    if len(xs) >= 20:
        out["p95"] = round(_pct(xs, 95), 3)
    if len(xs) >= 100:
        out["p99"] = round(_pct(xs, 99), 3)
    return out


def _port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _has_generations() -> bool:
    return (BACKEND / "scripts" / "datasets.py").exists()


def bench_build(reps: int) -> dict:
    sys.path.insert(0, str(BACKEND))
    times: dict[str, list[float]] = {}
    if not _has_generations():
        from scripts import seed_synthetic as seed
        for _ in range(reps):
            with tempfile.TemporaryDirectory() as d:
                seed.DB_PATH = Path(d) / "demo.duckdb"
                t = time.perf_counter()
                seed.build_duckdb()
                times.setdefault("build_duckdb_total_ms", []).append((time.perf_counter() - t) * 1000)
        return {k: _summ(v) for k, v in times.items()}
    from scripts import datasets as ds
    src = ds.active_parquet_dir(BACKEND / "data")
    for _ in range(reps):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            cand = ds.Candidate.create(data, base=None)
            shutil.copytree(src, cand.parquet_dir, dirs_exist_ok=True, copy_function=shutil.copyfile)
            timings = cand.finalize_timed(producer={"tool": "benchmark"}, aoi_entries=None,
                                          carry_manifest=ds.load_active_manifest(BACKEND / "data"))
            for k, v in timings.items():
                times.setdefault(k, []).append(v)
    return {k: _summ(v) for k, v in times.items()}


def bench_publish(reps: int) -> dict | None:
    if not _has_generations():
        return None
    sys.path.insert(0, str(BACKEND))
    from scripts import datasets as ds
    src = ds.active_parquet_dir(BACKEND / "data")
    lat = []
    with tempfile.TemporaryDirectory() as d:
        data = Path(d)
        gens = []
        for _ in range(2):
            cand = ds.Candidate.create(data, base=None)
            shutil.copytree(src, cand.parquet_dir, dirs_exist_ok=True, copy_function=shutil.copyfile)
            gens.append(cand.finalize(producer={"tool": "benchmark"},
                                      carry_manifest=ds.load_active_manifest(BACKEND / "data")))
        for i in range(reps):
            g = gens[i % 2]
            t = time.perf_counter()
            ds.activate(data, g, validated=True)
            lat.append((time.perf_counter() - t) * 1000)
    return {"pointer_publication_ms": _summ(lat)}


_STARTUP = r"""
import resource, sys, time, json, os
t0 = time.perf_counter()
sys.path.insert(0, os.environ["PE_BENCH_BACKEND"])
from fastapi.testclient import TestClient
from app import main
with TestClient(main.app) as c:
    t1 = time.perf_counter()
    n = len(main.db.bundles)
print(json.dumps({"startup_ms": (t1 - t0) * 1000, "bundles": n,
                  "peak_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024}))
"""


def _env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("INSAR_", "REDIS"))}
    env.update({"PE_BENCH_BACKEND": str(BACKEND), "PYTHONDONTWRITEBYTECODE": "1", "INSAR_ENV": "development"})
    return env


def bench_startup(reps: int) -> dict:
    ms, rss, n = [], [], None
    for _ in range(reps):
        r = subprocess.run([sys.executable, "-c", _STARTUP], env=_env(), cwd=str(BACKEND),  # nosec B603  # this interpreter running the literal _STARTUP snippet; no shell
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise SystemExit(f"startup failed: {r.stderr[-2000:]}")
        d = json.loads(r.stdout.strip().splitlines()[-1])
        ms.append(d["startup_ms"])
        rss.append(d["peak_rss_mib"])
        n = d["bundles"]
    return {"cold_startup_ms": _summ(ms), "peak_rss_mib": _summ(rss), "bundles": n}


async def _load(port: int, codes: list[str], total: int, conc: int) -> tuple[list[float], int, float, int]:
    import httpx
    lat, errors, size = [], 0, 0
    q = list(range(total))
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=30) as c:
        async def worker():
            nonlocal errors, size
            while q:
                i = q.pop()
                t = time.perf_counter()
                r = await c.get(f"/aoi/{codes[i % len(codes)]}/bundle")
                lat.append((time.perf_counter() - t) * 1000)
                if r.status_code != 200:
                    errors += 1
                size = max(size, len(r.content))
        t0 = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(conc)))
        wall = time.perf_counter() - t0
    return lat, errors, wall, size


def bench_bundle() -> dict:
    import httpx
    port = _port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port),  # nosec B603  # this interpreter running uvicorn on a port from _port(); literal argv, no shell
                             "--no-access-log", "--log-level", "warning"], env=_env(), cwd=str(BACKEND),
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for _ in range(600):
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            raise SystemExit("API did not start")
        codes = httpx.get(f"http://127.0.0.1:{port}/health").json()["aois"]
        asyncio.run(_load(port, codes, 50, 5))                         # warm-up
        out = {"aois": codes}
        for label, total, conc in (("single_client", 200, 1), ("c10", 1000, 10)):
            lat, err, wall, size = asyncio.run(_load(port, codes, total, conc))
            out[label] = {**_summ(lat), "requests": total, "concurrency": conc, "errors": err,
                          "error_rate": err / total, "throughput_rps": round(total / wall, 1),
                          "max_bundle_bytes": size}
        return out
    finally:
        proc.terminate()
        proc.wait(timeout=30)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--reps", type=int, default=10)
    ap.add_argument("--publish-reps", type=int, default=60)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--backend", type=Path, help="backend tree to measure (default: this checkout's)")
    a = ap.parse_args()
    global BACKEND
    if a.backend:
        BACKEND = a.backend.resolve()
    import duckdb
    out = {"label": a.label, "env": {
        "machine": platform.machine(), "cpu": _cpu(), "nproc": os.cpu_count(), "ram_gib": _ram(),
        "os": platform.platform(), "python": platform.python_version(), "duckdb": duckdb.__version__,
        "data_bytes": _du(BACKEND / "data"), "generations": _has_generations(), "loadavg": os.getloadavg()}}
    out["build"] = bench_build(a.reps)
    out["publish"] = bench_publish(a.publish_reps)
    out["startup"] = bench_startup(a.reps)
    out["bundle"] = bench_bundle()
    out["env"]["loadavg_end"] = os.getloadavg()
    text = json.dumps(out, indent=1)
    print(text)
    if a.out:
        a.out.write_text(text)
    return 0


def _cpu() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor()


def _ram() -> float:
    try:
        kb = int(Path("/proc/meminfo").read_text().split()[1])
        return round(kb / 2**20, 1)
    except (OSError, ValueError, IndexError):
        return float("nan")


def _du(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


if __name__ == "__main__":
    sys.exit(main())
