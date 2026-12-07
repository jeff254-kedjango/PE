"""InSAR dataset-generation and API-startup benchmark, per variant and per fixture scale.

    InSAR venv, from the repository root (fixtures: dev/bench/insar_fixture.py):
    python dev/bench/insar_scale_bench.py generation --fixtures DIR --scales 1,10,50,100 \
        --variant orig=TREE --variant base=TREE --variant new=TREE [--rounds 3] --out FILE
    python dev/bench/insar_scale_bench.py api        (same arguments)

  variant   a backend tree, measured from its own directory with the SAME interpreter: `orig`
            (f79a601: no dataset generations — seed_synthetic.build_duckdb over the Parquet, legacy
            data/demo.duckdb), `base` (7d30e6f: generations, the first implementation), `new`.
            Trees are `git archive <commit> InSAR-Final-main/backend` extractions; nothing in any
            tree's data/ is modified except the orig tree's data/demo.duckdb (api: rebuilt per scale).

generation  per round, one fresh process per variant (rounds interleaved, variant order rotated);
            per repetition, from scratch:
              prep          Candidate.create                                  (orig: mkdir)
              geoparquet    write every partition (zstd), from the fixture read beforehand (untimed)
              finalize      Candidate.finalize_timed (its stages reported)    (orig: build_duckdb)
              publish       activate(validated=True)                          (orig: —)
              validate      validate_generation(gen) — the stand-alone, from-disk validation that
                            activate(validated=False) / the CLI run (orig: —)
            plus CPU seconds, peak RSS (VmHWM reset before finalize), generation size on disk and
            the peak extra disk while finalizing (sampled every 20 ms).
api         per round and variant: cold starts in fresh processes (import app.main + lifespan:
            dataset resolution, validation, every bundle) — wall time, peak RSS, CPU seconds; then
            uvicorn (1 worker) and per-endpoint sequential latency after a warm-up.
Every measurement is gated on a quiet host and re-run when disturbed (insar_bench_common.py).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess  # nosec B404  # starts the code under test with fixed argv
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import insar_bench_common as common  # noqa: E402

AOIS = ("huruma", "kileleshwa", "kilimani", "mombasa", "south_c")
DEFAULT_REPS = {1: (5, 30), 10: (2, 10), 50: (1, 3), 100: (1, 3)}       # (warm-up, measured) per round
DEFAULT_STARTS = {1: (5, 30), 10: (1, 5), 50: (1, 3), 100: (1, 3)}


# ---- child: generation --------------------------------------------------------------------------

def _gen_child(variant: str, fixture: Path, warmup: int, reps: int, work: Path) -> dict:
    import contextlib
    import io
    import pyarrow.parquet as pq
    os.environ["INSAR_DUCKDB_TEMP_DIR"] = str(work / "duckdb-tmp")
    stages: dict[str, list] = {}
    parts = sorted((t, p.name.split("=")[1], p / "data.parquet") for t in ("buildings", "subsidence", "env_index", "coh_series")
                   for p in (fixture / t).iterdir())
    if variant != "orig":
        from scripts import aois, datasets as ds
    else:
        from scripts import seed_synthetic as seed

    for rep in range(warmup + reps):
        d = Path(tempfile.mkdtemp(dir=work))
        rec: dict = {}
        cpu0 = common.self_cpu()
        t0 = time.perf_counter()
        if variant == "orig":
            out = d / "parquet"
            out.mkdir()
        else:
            cand = ds.Candidate.create(d / "data", base=None)
        rec["prep_ms"] = (time.perf_counter() - t0) * 1000
        geo = 0.0
        for table, code, f in parts:
            tbl = pq.ParquetFile(f).read()
            g0 = time.perf_counter()
            if variant == "orig":
                (out / table / f"aoi={code}").mkdir(parents=True, exist_ok=True)
                pq.write_table(tbl, out / table / f"aoi={code}" / "data.parquet", compression="zstd")
            else:
                cand.write_partition(table, code, tbl)
            geo += time.perf_counter() - g0
            del tbl
        if variant == "orig":                 # the original seeder wrote the registry with the Parquet
            g0 = time.perf_counter()
            seed.PARQUET_DIR = out
            seed.write_aoi_registry()
            geo += time.perf_counter() - g0
        rec["geoparquet_ms"] = geo * 1000
        rec["rss_before_finalize_mib"] = round(common.proc_status().get("VmRSS", 0) / 1024, 1)
        common.reset_peak_rss()
        sampler = _DiskSampler([d, work / "duckdb-tmp"]).start()
        cpu1 = common.self_cpu()
        t1 = time.perf_counter()
        if variant == "orig":
            seed.PARQUET_DIR = out
            seed.DB_PATH = d / "demo.duckdb"
            with contextlib.redirect_stdout(io.StringIO()):
                seed.build_duckdb()
            rec["finalize_ms"] = (time.perf_counter() - t1) * 1000
        else:
            entries = {c: ds.seeded_entry(aois.by_code(c), "synthetic") for c in AOIS}
            with contextlib.redirect_stdout(io.StringIO()):
                st = cand.finalize_timed(producer={"tool": "insar_scale_bench"}, aoi_entries=entries)
            rec["finalize_ms"] = (time.perf_counter() - t1) * 1000
            rec.update({f"finalize.{k}": v for k, v in st.items()})
        rec["finalize_cpu_s"] = common.self_cpu() - cpu1
        rec["finalize_peak_rss_mib"] = common.peak_rss_mib()
        before_disk = common.du(d)
        rec["disk_peak_during_finalize_bytes"] = sampler.stop()
        rec["generation_bytes"] = before_disk
        if variant != "orig":
            p0 = time.perf_counter()
            with contextlib.redirect_stdout(io.StringIO()):
                ds.activate(d / "data", cand.dir, validated=True, reason="bench")
            rec["publish_ms"] = (time.perf_counter() - p0) * 1000
            common.reset_peak_rss()
            v0, vc = time.perf_counter(), common.self_cpu()
            ds.validate_generation(cand.dir)
            rec["validate_ms"] = (time.perf_counter() - v0) * 1000
            rec["validate_cpu_s"] = common.self_cpu() - vc
            rec["validate_peak_rss_mib"] = common.peak_rss_mib()
        rec["end_to_end_ms"] = (time.perf_counter() - t0) * 1000 - rec.get("validate_ms", 0.0)
        rec["end_to_end_cpu_s"] = common.self_cpu() - cpu0 - rec.get("validate_cpu_s", 0.0)
        _rmtree(d)
        if rep >= warmup:
            for k, v in rec.items():
                stages.setdefault(k, []).append(v)
    return {"samples": stages, "process_peak_rss_mib": round(common.proc_status().get("VmHWM", 0) / 1024, 1)}


class _DiskSampler:
    def __init__(self, paths):
        self.paths, self.peak, self._stop = paths, 0, threading.Event()

    def start(self):
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()
        return self

    def _run(self):
        while not self._stop.is_set():
            self.peak = max(self.peak, sum(common.du(p) for p in self.paths if p.exists()))
            self._stop.wait(0.02)

    def stop(self) -> int:
        self._stop.set()
        self.t.join()
        self.peak = max(self.peak, sum(common.du(p) for p in self.paths if p.exists()))
        return self.peak


def _rmtree(d: Path) -> None:
    for root, dirs, files in os.walk(d):
        os.chmod(root, 0o755)  # nosec B103  # the benchmark's own sealed scratch generations, before deleting them
    shutil.rmtree(d, ignore_errors=True)


# ---- child: cold start -------------------------------------------------------------------------------

_STARTUP = r"""
import os, sys, time, json, resource
t0 = time.perf_counter()
sys.path.insert(0, os.getcwd())
from fastapi.testclient import TestClient
from app import main
t1 = time.perf_counter()
with TestClient(main.app) as c:
    t2 = time.perf_counter()
    n = len(main.db.bundles); size = sum(len(b) for b in main.db.bundles.values())
r = resource.getrusage(resource.RUSAGE_SELF)
hwm = [l for l in open("/proc/self/status") if l.startswith("VmHWM")][0].split()[1]
print(json.dumps({"startup_ms": (t2 - t0) * 1000, "import_ms": (t1 - t0) * 1000, "lifespan_ms": (t2 - t1) * 1000,
                  "bundles": n, "bundle_bytes": size, "peak_rss_mib": int(hwm) / 1024,
                  "cpu_s": r.ru_utime + r.ru_stime}))
"""


def _env(variant: str, data_dir: Path | None, work: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("INSAR_", "REDIS"))}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "INSAR_ENV": "development",
                "INSAR_DUCKDB_TEMP_DIR": str(work / "duckdb-tmp")})
    if data_dir is not None:
        env["INSAR_DATA_DIR"] = str(data_dir)
    return env


def _prepare_api_data(variant: str, tree: Path, fixture: Path, work: Path) -> Path | None:
    """orig: tree/data/demo.duckdb over the fixture. base/new: a published generation of it."""
    if variant == "orig":
        code = ("import sys; sys.path.insert(0, '.'); from pathlib import Path; from scripts import seed_synthetic as s;"
                f"s.PARQUET_DIR = Path({str(fixture)!r}); s.write_aoi_registry(); s.build_duckdb()")
        subprocess.run([sys.executable, "-c", code], cwd=tree, check=True, capture_output=True,  # nosec B603  # this interpreter running the snippet above; the fixture path is embedded with repr(), no shell
                       env=_env(variant, None, work))
        return None
    data = work / f"api-data-{variant}"
    if (data / "active.json").exists():
        _rmtree(data)
    code = f"""
import sys, shutil; sys.path.insert(0, '.')
from pathlib import Path
from scripts import datasets as ds, aois
fx = Path({str(fixture)!r}); d = Path({str(data)!r})
c = ds.Candidate.create(d, base=None)
for t in ds.TABLES:
    shutil.copytree(fx / t, c.parquet_dir / t, copy_function=shutil.copyfile, dirs_exist_ok=True)
c.finalize(producer={{"tool": "insar_scale_bench"}}, aoi_entries={{a: ds.seeded_entry(aois.by_code(a), "synthetic") for a in {AOIS!r}}})
ds.activate(d, c.dir, validated=True, reason="bench")
"""
    r = subprocess.run([sys.executable, "-c", code], cwd=tree, capture_output=True, text=True,  # nosec B603  # this interpreter running the snippet above; the two paths are embedded with repr(), no shell
                       env=_env(variant, data, work))
    if r.returncode:
        raise SystemExit(f"{variant}: preparing API data failed: {r.stderr[-3000:]}")
    return data


def _api_child(variant: str, tree: Path, data: Path | None, warmup: int, reps: int, work: Path,
               endpoint_reqs: int) -> dict:
    samples: dict[str, list] = {}
    for i in range(warmup + reps):
        r = subprocess.run([sys.executable, "-c", _STARTUP], cwd=tree, env=_env(variant, data, work),  # nosec B603  # this interpreter running the literal _STARTUP snippet; no shell
                           capture_output=True, text=True, timeout=3600)
        if r.returncode:
            return {"error": r.stderr[-3000:]}
        d = json.loads(r.stdout.strip().splitlines()[-1])
        if i >= warmup:
            for k, v in d.items():
                samples.setdefault(k, []).append(v)
    out = {"cold_start": {k: common.summ(v) for k, v in samples.items()}, "samples": samples}
    if endpoint_reqs:
        out["endpoints"] = _endpoints(variant, tree, data, work, endpoint_reqs)
    return out


def _endpoints(variant, tree, data, work, n) -> dict:
    import httpx
    port = common.free_port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port),  # nosec B603  # this interpreter running uvicorn on a port from free_port(); literal argv, no shell
                             "--no-access-log", "--log-level", "warning"], cwd=tree,
                            env=_env(variant, data, work), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(36000):
            try:
                if httpx.get(base + "/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        bboxes = {"huruma": (36.870, -1.250, 36.876, -1.244), "mombasa": (39.664, -4.064, 39.670, -4.058),
                  "kilimani": (36.784, -1.293, 36.790, -1.287)}
        ids = {"huruma": 100000, "mombasa": 200000, "kilimani": 100000}
        meta = "/health/dataset" if variant != "orig" else "/health"
        eps = {"dataset_metadata": lambda i: meta, "aois": lambda i: "/aois",
               "bundle": lambda i: f"/aoi/{AOIS[i % 5]}/bundle",
               "buildings_bbox": lambda i: "/buildings?aoi={0}&minlon={1}&minlat={2}&maxlon={3}&maxlat={4}".format(
                   list(bboxes)[i % 3], *bboxes[list(bboxes)[i % 3]]),
               "buildings_at_date": lambda i: "/buildings/at-date?aoi={0}&minlon={1}&minlat={2}&maxlon={3}&maxlat={4}"
               "&obs_date=2025-06-01".format(list(bboxes)[i % 3], *bboxes[list(bboxes)[i % 3]]),
               "timeseries": lambda i: f"/buildings/{ids[list(ids)[i % 3]] + (i * 37) % 1100}/timeseries?aoi={list(ids)[i % 3]}",
               "risk_summary": lambda i: f"/risk-summary?aoi={AOIS[i % 5]}"}
        out = {}
        with httpx.Client(base_url=base, timeout=120) as c:
            for name, url in eps.items():
                for i in range(20):
                    c.get(url(i))
                lat, errors, size = [], 0, 0
                for i in range(n):
                    t = time.perf_counter()
                    r = c.get(url(i))
                    lat.append((time.perf_counter() - t) * 1000)
                    errors += r.status_code != 200
                    size = max(size, len(r.content))
                out[name] = {**common.summ(lat), "errors": errors, "max_response_bytes": size}
        st = common.proc_status(proc.pid)
        out["server_rss_mib_after"] = round(st.get("VmRSS", 0) / 1024, 1)
        out["server_peak_rss_mib"] = round(st.get("VmHWM", 0) / 1024, 1)
        return out
    finally:
        proc.terminate()
        proc.wait(timeout=60)


# ---- parent ---------------------------------------------------------------------------------------------

def _run_child(argv: list[str], cwd: Path) -> tuple[dict, float]:
    attempts = []
    for attempt in range(common.MAX_ATTEMPTS):
        quiet = common.wait_quiet()
        f = common.Foreign().start()
        probe = common.cpu_probe_ms()
        r = subprocess.run([sys.executable, str(Path(__file__).resolve()), *argv], cwd=cwd, capture_output=True, text=True)  # nosec B603  # this interpreter re-running this file; argv is built by main() from the operator's own CLI, no shell
        foreign = f.cores()
        if r.returncode:
            raise SystemExit(f"child failed: {' '.join(argv)}\n{r.stderr[-4000:]}")
        res = json.loads(r.stdout.strip().splitlines()[-1])
        res["host"] = {"foreign_cores": foreign, "foreign_before": quiet, "cpu_probe_ms": probe,
                       "attempt": attempt + 1, "loadavg": os.getloadavg()}
        attempts.append(foreign)
        if foreign <= common.DISTURBED_CPU:
            break
        print(f"    disturbed ({foreign} foreign cores) — re-running", flush=True)
    res["host"]["rejected_foreign_cores"] = attempts[:-1]
    if foreign > common.DISTURBED_CPU:
        res["host"]["disturbed"] = True
    return res, foreign


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("generation", "api"):
        p = sub.add_parser(name)
        p.add_argument("--fixtures", type=Path, required=True)
        p.add_argument("--scales", default="1,10,50,100")
        p.add_argument("--variant", action="append", required=True, help="name=backend tree")
        p.add_argument("--rounds", type=int, default=3)
        p.add_argument("--reps", help="scale:warmup:measured,… (overrides the defaults)")
        p.add_argument("--endpoint-requests", type=int, default=200)
        p.add_argument("--out", type=Path, required=True)
    c = sub.add_parser("_gen_child")
    c.add_argument("variant")
    c.add_argument("fixture", type=Path)
    c.add_argument("warmup", type=int)
    c.add_argument("reps", type=int)
    c.add_argument("work", type=Path)
    a2 = sub.add_parser("_api_child")
    a2.add_argument("variant")
    a2.add_argument("tree", type=Path)
    a2.add_argument("data")
    a2.add_argument("warmup", type=int)
    a2.add_argument("reps", type=int)
    a2.add_argument("work", type=Path)
    a2.add_argument("endpoint_requests", type=int)
    a = ap.parse_args()

    if a.cmd == "_gen_child":
        sys.path.insert(0, os.getcwd())
        a.work.mkdir(parents=True, exist_ok=True)
        print(json.dumps(_gen_child(a.variant, a.fixture, a.warmup, a.reps, a.work)))
        return 0
    if a.cmd == "_api_child":
        a.work.mkdir(parents=True, exist_ok=True)
        print(json.dumps(_api_child(a.variant, a.tree, None if a.data == "-" else Path(a.data), a.warmup,
                                    a.reps, a.work, a.endpoint_requests)))
        return 0

    variants = dict(v.split("=", 1) for v in a.variant)
    variants = {k: Path(v).resolve() for k, v in variants.items()}
    reps = dict(DEFAULT_REPS if a.cmd == "generation" else DEFAULT_STARTS)
    for spec in (a.reps.split(",") if a.reps else []):
        s, w, m = (int(x) for x in spec.split(":"))
        reps[s] = (w, m)
    fds, waited = common.host_lock()
    out = {"cmd": a.cmd, "argv": sys.argv, "env": common.env_record(), "lock_wait_s": waited,
           "variants": {k: str(v) for k, v in variants.items()}, "scales": {}}
    work_root = Path(tempfile.mkdtemp(prefix=f"insar-{a.cmd}-", dir=os.environ.get("BENCH_WORK")))
    try:
        for scale in [int(s) for s in a.scales.split(",")]:
            fixture = (a.fixtures / f"x{scale}" / "parquet").resolve()
            meta = json.loads((fixture.parent / "fixture.json").read_text())
            w, m = reps.get(scale, (1, 3))
            res = {"fixture": meta, "warmup": w, "measured": m, "rounds": []}
            data = {}
            if a.cmd == "api":
                for name, tree in variants.items():
                    data[name] = _prepare_api_data(name, tree, fixture, work_root / name)
            names = list(variants)
            for rnd in range(a.rounds):
                order = names[rnd % len(names):] + names[:rnd % len(names)]
                rr = {}
                for name in order:
                    tree = variants[name]
                    work = work_root / name
                    if a.cmd == "generation":
                        argv = ["_gen_child", name, str(fixture), str(w), str(m), str(work)]
                    else:
                        if name == "orig":                    # its fixed data/demo.duckdb → this scale
                            _prepare_api_data(name, tree, fixture, work)
                        argv = ["_api_child", name, str(tree), str(data.get(name) or "-"), str(w), str(m), str(work),
                                str(a.endpoint_requests)]
                    print(f"[{a.cmd}] x{scale} round {rnd + 1} {name} …", flush=True)
                    t0 = time.monotonic()
                    rr[name], _ = _run_child(argv, tree)
                    rr[name]["wall_s"] = round(time.monotonic() - t0, 1)
                    if a.cmd == "generation":
                        rr[name]["summary"] = {k: common.summ(v) for k, v in rr[name]["samples"].items()}
                        print(f"    finalize median {rr[name]['summary']['finalize_ms']['median']:.1f} ms "
                              f"({rr[name]['host']['foreign_cores']} foreign cores)", flush=True)
                    else:
                        cs = rr[name].get("cold_start", {}).get("startup_ms", {})
                        print(f"    cold start median {cs.get('median')} ms", flush=True)
                res["rounds"].append(rr)
                a.out.write_text(json.dumps({**out, "scales": {**out["scales"], str(scale): res}}, indent=1))
            out["scales"][str(scale)] = res
            a.out.write_text(json.dumps(out, indent=1))
    finally:
        _rmtree(work_root)
        for fd in fds:
            fd.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
