"""InSAR dataset memory benchmark: whole-workload memory of generation and validation, per stage,
per variant, per scale; memory stability over repeated validations; concurrent validations.

    InSAR venv, from the repository root (fixtures: dev/bench/insar_fixture.py):
    python dev/bench/insar_memory_bench.py generation --fixtures DIR --scales 1,10,50,100 --rounds 3 \
        --variant hist=TREE --variant selA=TREE --variant cand=TREE --out FILE
    python dev/bench/insar_memory_bench.py stability  --fixtures DIR --scale 1 --variant cand=TREE --out FILE
    python dev/bench/insar_memory_bench.py concurrent --fixtures DIR --scale 10 --n 2 --variant cand=TREE --out FILE

MEASUREMENT BOUNDARY. Linux cgroup v2 would be the reference boundary, but this host cannot create
one for an unprivileged user (the cgroup2 root is root-owned, no systemd user session, sudo needs a
password: recorded in the result's `boundary`). The fallback, used for every variant alike:

  * every measured run is a FRESH process (the workload) started by this script; an external
    monitor thread samples the workload's whole process tree — the workload and every descendant
    (forked validators, uvicorn workers) — every 20 ms (tree re-discovered every 100 ms);
  * per process it reads /proc/<pid>/smaps_rollup: PSS (anonymous / file / shmem split), RSS, swap;
  * UNIQUE memory of the tree = the sum of PSS (shared pages divided among their sharers). The sum
    of RSS is also reported but double-counts shared pages: it is never presented as unique memory;
  * per-process peak RSS: the largest sampled RSS, and ru_maxrss of the workload (exact, from
    wait4); sampled peaks can miss spikes shorter than 20 ms;
  * OOM kills: /proc/vmstat oom_kill before / after (host-wide counter); swap: per-process Swap and
    host SwapFree. Kernel memory is NOT available per process without a cgroup (reported as such).
  * Python-managed allocations are measured in SEPARATE runs (--tracemalloc), never in the official
    ones (tracemalloc slows Python and adds its own memory); native = tree PSS − Python traced.

STAGES (markers written by the workload, CLOCK_MONOTONIC, shared with the monitor):
  prepare   Candidate.create + the fixture's partitions copied in (file copy: the producer's own
            memory for generating data is not part of the dataset framework being measured)
  finalize  Candidate.finalize
  publish   activate(validated=True)
  validate  validate_generation(generation) — stand-alone, from disk
After each stage the workload pauses 300 ms (excluded from timings) so the monitor sees settled
memory. Per stage: entry (last sample before), peak, increment (peak − entry), after (settled).
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess  # nosec B404  # starts the code under test with fixed argv
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import insar_bench_common as common  # noqa: E402

AOIS = ("huruma", "kileleshwa", "kilimani", "mombasa", "south_c")
STAGES = ("prepare", "finalize", "publish", "validate")
_FIELDS = ("Rss", "Pss", "Pss_Anon", "Pss_File", "Pss_Shmem", "Swap")


smaps = common.smaps


def oom_kills() -> int:
    for line in Path("/proc/vmstat").read_text().splitlines():
        if line.startswith("oom_kill "):
            return int(line.split()[1])
    return -1


def swap_free_kb() -> int:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("SwapFree"):
            return int(line.split()[1])
    return -1


class Monitor(threading.Thread):
    """Samples the process tree of `root` until stopped."""

    def __init__(self, root: int, interval: float = 0.02):
        super().__init__(daemon=True)
        self.root, self.interval, self.samples = root, interval, []
        self.per_pid_peak: dict[int, dict] = {}
        self.stop_ev = threading.Event()

    def run(self):
        pids, last_scan = [self.root], 0.0
        while not self.stop_ev.is_set():
            now = time.monotonic()
            if now - last_scan > 0.1:
                pids, last_scan = common.process_tree(self.root), now
            tot = dict.fromkeys(_FIELDS, 0)
            n = 0
            for p in pids:
                s = smaps(p)
                if s is None:
                    continue
                n += 1
                for k in _FIELDS:
                    tot[k] += s.get(k, 0)
                pk = self.per_pid_peak.setdefault(p, {"Rss": 0, "Pss": 0})
                pk["Rss"], pk["Pss"] = max(pk["Rss"], s.get("Rss", 0)), max(pk["Pss"], s.get("Pss", 0))
            if n:
                self.samples.append((now, n, tot))
            self.stop_ev.wait(self.interval)


def analyse(samples, markers) -> dict:
    """Per-stage entry / peak / increment / after (MiB of tree PSS) + end-to-end peaks."""
    mib = lambda kb: round(kb / 1024, 1)  # noqa: E731
    out = {"stages": {}}
    if not samples:
        return out
    pss = [(t, s["Pss"]) for t, _, s in samples]
    enters = {m["stage"]: m["t"] for m in markers if m["event"] == "enter"}
    exits = {m["stage"]: m["t"] for m in markers if m["event"] == "exit"}
    settled = {m["stage"]: m["t"] for m in markers if m["event"] == "settled"}
    for st in enters:
        t0, t1 = enters[st], exits.get(st)
        if t1 is None:
            continue
        before = [v for t, v in pss if t <= t0]
        during = [v for t, v in pss if t0 <= t <= t1]
        after = [v for t, v in pss if t1 < t <= settled.get(st, t1 + 0.3)]
        entry = before[-1] if before else (during[0] if during else 0)
        peak = max(during + ([entry] if entry else [])) if during or entry else 0
        out["stages"][st] = {"entry_mib": mib(entry), "peak_mib": mib(peak), "increment_mib": mib(peak - entry),
                             "after_mib": mib(after[-1]) if after else None,
                             "seconds": round(t1 - t0, 4), "samples": len(during)}
    out["peak_tree_pss_mib"] = mib(max(s["Pss"] for _, _, s in samples))
    out["peak_tree_rss_sum_mib_not_unique"] = mib(max(s["Rss"] for _, _, s in samples))
    out["peak_tree_pss_anon_mib"] = mib(max(s["Pss_Anon"] for _, _, s in samples))
    out["peak_tree_pss_file_mib"] = mib(max(s["Pss_File"] for _, _, s in samples))
    out["peak_tree_swap_mib"] = mib(max(s["Swap"] for _, _, s in samples))
    out["max_processes"] = max(n for _, n, _ in samples)
    return out


# ---- the workload (fresh process, in the variant's backend tree) ------------------------------------

def _mark(fd, stage, event):
    os.write(fd, (json.dumps({"stage": stage, "event": event, "t": time.monotonic()}) + "\n").encode())


def workload_generation(fixture: Path, work: Path, marker_fd: int, trace: bool) -> dict:
    import shutil
    sys.path.insert(0, os.getcwd())
    import contextlib
    import io
    if trace:
        import tracemalloc
        tracemalloc.start()
    from scripts import aois, datasets as ds
    py = {}

    def stage(name, fn):
        if trace:
            tracemalloc.reset_peak()
        _mark(marker_fd, name, "enter")
        with contextlib.redirect_stdout(io.StringIO()):
            r = fn()
        _mark(marker_fd, name, "exit")
        if trace:
            py[name] = round(tracemalloc.get_traced_memory()[1] / 2**20, 1)
        time.sleep(0.3)
        _mark(marker_fd, name, "settled")
        return r
    data = work / "data"
    state = {}

    def prepare():
        c = ds.Candidate.create(data, base=None)
        for t in ds.TABLES:
            shutil.copytree(fixture / t, c.parquet_dir / t, copy_function=shutil.copyfile, dirs_exist_ok=True)
        state["c"] = c
    stage("prepare", prepare)
    entries = {a: ds.seeded_entry(aois.by_code(a), "synthetic") for a in AOIS}
    timings = {}
    stage("finalize", lambda: timings.update(state["c"].finalize_timed(producer={"tool": "insar_memory_bench"},
                                                                       aoi_entries=entries)))
    stage("publish", lambda: ds.activate(data, state["c"].dir, validated=True, reason="bench"))
    stage("validate", lambda: ds.validate_generation(state["c"].dir))
    out = {"finalize_timings_ms": {k: round(v, 1) for k, v in timings.items()}}
    plan = getattr(state["c"], "plan", None)
    if plan is not None:
        out["plan"] = plan.as_dict()
    if trace:
        out["python_traced_peak_mib"] = py
    return out


def workload_stability(gen: Path, warmup: int, cycles: int, marker_fd: int) -> dict:
    import gc
    sys.path.insert(0, os.getcwd())
    from scripts import datasets as ds
    for i in range(warmup + cycles):
        _mark(marker_fd, f"cycle{i}", "enter")
        ds.validate_generation(gen)
        _mark(marker_fd, f"cycle{i}", "exit")
        gc.collect()
        time.sleep(0.5)
        _mark(marker_fd, f"cycle{i}", "settled")
    return {}


def workload_startup(marker_fd: int) -> dict:
    """import app.main + the lifespan (dataset resolution, validation — forked or not — and every
    bundle), as the previous cold-start benchmark; the whole tree is measured."""
    _mark(marker_fd, "startup", "enter")
    t0 = time.perf_counter()
    sys.path.insert(0, os.getcwd())
    from fastapi.testclient import TestClient
    from app import main
    t1 = time.perf_counter()
    with TestClient(main.app) as client:
        t2 = time.perf_counter()
        n = len(main.db.bundles)
        ok = client.get("/aoi/huruma/bundle").status_code          # ready to serve a valid request
        t3 = time.perf_counter()
        sv = main.db.dataset.get("startup_validation") or {}
        phases = main.db.dataset.get("startup_ms")                 # None on trees without it
    _mark(marker_fd, "startup", "exit")
    return {"startup_ms": round((t2 - t0) * 1000, 1), "import_ms": round((t1 - t0) * 1000, 1),
            "lifespan_ms": round((t2 - t1) * 1000, 1), "first_request_ms": round((t3 - t2) * 1000, 1),
            "first_request_status": ok, "bundles": n, "phases_ms": phases,
            "validator_ms": sv.get("ms"), "validator_peak_rss_mib": sv.get("validator_peak_rss_mib"),
            "receipts": sv.get("receipts")}


def workload_validate(gen: Path, marker_fd: int) -> dict:
    sys.path.insert(0, os.getcwd())
    from scripts import datasets as ds
    _mark(marker_fd, "validate", "enter")
    report: dict = {}
    t0 = time.monotonic()
    try:
        try:
            ds.validate_generation(gen, report=report)
        except TypeError:                      # baselines without the report parameter
            ds.validate_generation(gen)
        ok = "ok"
    except Exception as e:  # noqa: BLE001 — admission rejection or failure, recorded
        ok = f"{type(e).__name__}: {str(e)[:300]}"
    _mark(marker_fd, "validate", "exit")
    adm = report.get("admission") or {}
    return {"outcome": ok, "start": t0, "admitted_at": adm.get("admitted_at"), "end": time.monotonic(),
            "waited_s": adm.get("waited_s"),
            "reserved_mib": round(adm.get("bytes", 0) / 2**20, 1),
            "reserved_by_others_at_admission_mib": round(adm.get("reserved_before", 0) / 2**20, 1)}


# ---- parent side ------------------------------------------------------------------------------------

def run_measured(tree: Path, argv: list[str], env_extra: dict | None = None, timeout: float = 7200) -> dict:
    """Run one fresh workload process under the monitor; return samples analysis + markers."""
    r, w = os.pipe()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("INSAR_", "REDIS"))}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", **(env_extra or {})})
    oom0, swap0 = oom_kills(), swap_free_kb()
    import resource
    ru0 = resource.getrusage(resource.RUSAGE_CHILDREN)
    t0 = time.monotonic()
    proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *argv, "--marker-fd", str(w)],  # nosec B603  # this interpreter re-running this file; argv is built by the cmd_* functions from the operator's own CLI, no shell
                            cwd=tree, env=env, pass_fds=(w,), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    os.close(w)
    mon = Monitor(proc.pid)
    mon.start()
    chunks = []

    def reader():
        while True:
            b = os.read(r, 65536)
            if not b:
                break
            chunks.append(b)
    rt = threading.Thread(target=reader, daemon=True)
    rt.start()
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
    mon.stop_ev.set()
    mon.join()
    rt.join(timeout=5)
    os.close(r)
    markers = [json.loads(x) for x in b"".join(chunks).decode().splitlines() if x.strip()]
    res = analyse(mon.samples, markers)
    ru1 = resource.getrusage(resource.RUSAGE_CHILDREN)
    res["cpu_s"] = round((ru1.ru_utime - ru0.ru_utime) + (ru1.ru_stime - ru0.ru_stime), 3)
    res.update({"returncode": proc.returncode, "wall_s": round(time.monotonic() - t0, 2),
                "oom_kills_during": oom_kills() - oom0, "host_swap_used_delta_mib": round((swap0 - swap_free_kb()) / 1024, 1),
                "per_process_peak_mib": sorted(({"pid": p, "rss": round(v["Rss"] / 1024, 1), "pss": round(v["Pss"] / 1024, 1)}
                                                for p, v in mon.per_pid_peak.items()), key=lambda x: -x["pss"])[:8],
                "markers": markers})
    try:
        res["workload"] = json.loads(out.decode().strip().splitlines()[-1]) if out.strip() else {}
    except ValueError:
        res["workload"] = {}
    if proc.returncode:
        res["stderr"] = err.decode()[-3000:]
    return res


def _rmtree(d: Path) -> None:
    import shutil
    for root, dirs, files in os.walk(d):
        os.chmod(root, 0o755)  # nosec B103  # the benchmark's own sealed scratch generations, before deleting them
    shutil.rmtree(d, ignore_errors=True)


DEFAULT_REPS = {1: (2, 34), 10: (1, 10), 50: (1, 3), 100: (1, 3)}   # fresh processes: (discarded, measured)


def cmd_generation(a) -> dict:
    variants = {k: Path(v).resolve() for k, v in (x.split("=", 1) for x in a.variant)}
    reps = dict(DEFAULT_REPS)
    for spec in (a.reps.split(",") if a.reps else []):
        s, w, m = (int(x) for x in spec.split(":"))
        reps[s] = (w, m)
    out = {"cmd": "generation", "boundary": BOUNDARY, "env": common.env_record(),
           "variants": {k: str(v) for k, v in variants.items()}, "scales": {}}
    names = list(variants)
    for scale in [int(s) for s in a.scales.split(",")]:
        fixture = (a.fixtures / f"x{scale}" / "parquet").resolve()
        w, m = reps.get(scale, (1, 3))
        res = {"fixture": json.loads((fixture.parent / "fixture.json").read_text()), "discarded": w, "measured": m,
               "rounds": []}
        for rnd in range(a.rounds):
            order = names[rnd % len(names):] + names[:rnd % len(names)]
            rr = {}
            for name in order:
                runs = []
                for i in range(w + m):
                    quiet = common.wait_quiet()
                    work = Path(tempfile.mkdtemp(dir=a.work))
                    f = common.Foreign().start()
                    res1 = run_measured(variants[name], ["_gen", str(fixture), str(work)] + (["--trace"] if a.trace else []),
                                        {"INSAR_DUCKDB_TEMP_DIR": str(work / "duckdb-tmp")})
                    res1["foreign_cores"], res1["foreign_before"] = f.cores(), quiet
                    _rmtree(work)
                    if res1["returncode"]:
                        raise SystemExit(f"{name} x{scale} failed:\n{res1.get('stderr')}")
                    if i >= w:
                        runs.append(res1)
                peaks = [r["peak_tree_pss_mib"] for r in runs]
                rr[name] = {"runs": runs, "peak_tree_pss_mib": peaks,
                            "round_median_peak_tree_pss_mib": statistics.median(peaks)}
                print(f"[memory] x{scale} round {rnd + 1} {name}: peak tree PSS median {statistics.median(peaks)} MiB "
                      f"(max {max(peaks)}), finalize {statistics.median(r['stages']['finalize']['seconds'] for r in runs) * 1000:.0f} ms",
                      flush=True)
            res["rounds"].append(rr)
            out["scales"][str(scale)] = res
            a.out.write_text(json.dumps(out, indent=1))
    return out


def _prepare_generation(tree: Path, fixture: Path, data: Path) -> Path:
    code = f"""
import sys, shutil, json; sys.path.insert(0, '.')
from pathlib import Path
from scripts import datasets as ds, aois
fx, d = Path({str(fixture)!r}), Path({str(data)!r})
c = ds.Candidate.create(d, base=None)
for t in ds.TABLES:
    shutil.copytree(fx / t, c.parquet_dir / t, copy_function=shutil.copyfile, dirs_exist_ok=True)
c.finalize(producer={{"tool": "insar_memory_bench"}}, aoi_entries={{a: ds.seeded_entry(aois.by_code(a), "synthetic") for a in {AOIS!r}}})
print(c.dir)
"""
    r = subprocess.run([sys.executable, "-c", code], cwd=tree, capture_output=True, text=True, check=True)  # nosec B603  # this interpreter running the snippet above; the two paths are embedded with repr(), no shell
    return Path(r.stdout.strip().splitlines()[-1])


def cmd_stability(a) -> dict:
    name, tree = a.variant[0].split("=", 1)
    tree = Path(tree).resolve()
    fixture = (a.fixtures / f"x{a.scale}" / "parquet").resolve()
    work = Path(tempfile.mkdtemp(dir=a.work))
    try:
        gen = _prepare_generation(tree, fixture, work / "data")
        if a.activate:      # pinned by the pointer: validations may reuse its own receipts
            code = ("import sys; sys.path.insert(0, '.'); from pathlib import Path; from scripts import datasets as ds; "
                    f"ds.activate(Path({str(work / 'data')!r}), {gen.name!r}, validated=True)")
            subprocess.run([sys.executable, "-c", code], cwd=tree, check=True, capture_output=True)  # nosec B603  # this interpreter running the snippet above; path and generation name are embedded with repr(), no shell
        common.wait_quiet()
        res = run_measured(tree, ["_stability", str(gen), str(a.warmup), str(a.cycles)],
                           dict(x.split("=", 1) for x in a.env))
    finally:
        _rmtree(work)
    settled = {}
    # settled tree PSS: the last sample before each cycle's "settled" marker
    marks = {(m["stage"], m["event"]): m["t"] for m in res["markers"]}
    out_cycles = []
    for i in range(a.warmup + a.cycles):
        ts = marks.get((f"cycle{i}", "settled"))
        te = marks.get((f"cycle{i}", "exit"))
        out_cycles.append({"cycle": i + 1, "warmup": i < a.warmup,
                           "seconds": round(te - marks[(f"cycle{i}", "enter")], 3) if te else None,
                           "peak_mib": res["stages"].get(f"cycle{i}", {}).get("peak_mib"),
                           "settled_pss_mib": res["stages"].get(f"cycle{i}", {}).get("after_mib")})
        settled[i] = ts
    measured = [c for c in out_cycles if not c["warmup"]]
    w1 = [c["settled_pss_mib"] for c in measured[0:5]]       # cycles 6–10
    w2 = [c["settled_pss_mib"] for c in measured[10:15]]     # cycles 16–20
    m1, m2 = statistics.median(w1), statistics.median(w2)
    xs = list(range(len(measured)))
    ys = [c["settled_pss_mib"] for c in measured]
    mx, my = statistics.mean(xs), statistics.mean(ys)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
    return {"cmd": "stability", "boundary": BOUNDARY, "variant": name, "scale": a.scale, "warmup": a.warmup,
            "activated": a.activate, "env": a.env,
            "cycles": out_cycles, "median_settled_cycles_6_10_mib": m1, "median_settled_cycles_16_20_mib": m2,
            "growth_pct": round((m2 - m1) / m1 * 100, 2), "settled_slope_mib_per_cycle": round(slope, 3),
            "peak_tree_pss_mib": res["peak_tree_pss_mib"], "oom_kills_during": res["oom_kills_during"]}


def cmd_startup(a) -> dict:
    """Cold API starts per variant, interleaved rounds, each a fresh process tree."""
    variants = {k: Path(v).resolve() for k, v in (x.split("=", 1) for x in a.variant)}
    fixture = (a.fixtures / f"x{a.scale}" / "parquet").resolve()
    work = Path(tempfile.mkdtemp(dir=a.work))
    out = {"cmd": "startup", "boundary": BOUNDARY, "env": common.env_record(), "scale": a.scale,
           "variants": {k: str(v) for k, v in variants.items()}, "rounds": []}
    try:
        data = {}
        for name, tree in variants.items():
            d = work / f"data-{name}"
            gen = _prepare_generation(tree, fixture, d)
            code = ("import sys; sys.path.insert(0, '.'); from pathlib import Path; from scripts import datasets as ds; "
                    f"ds.activate(Path({str(d)!r}), {gen.name!r}, validated=True)")
            subprocess.run([sys.executable, "-c", code], cwd=tree, check=True, capture_output=True)  # nosec B603  # this interpreter running the snippet above; path and generation name are embedded with repr(), no shell
            data[name] = d
        names = list(variants)
        for rnd in range(a.rounds):
            order = names[rnd % len(names):] + names[:rnd % len(names)]
            rr = {}
            for name in order:
                runs = []
                for i in range(a.discard + a.reps):
                    common.wait_quiet()
                    r1 = run_measured(variants[name], ["_startup"], {"INSAR_DATA_DIR": str(data[name]),
                                                                     "INSAR_ENV": "development",
                                                                     "INSAR_DUCKDB_TEMP_DIR": str(work / "tmp")})
                    if r1["returncode"]:
                        raise SystemExit(f"{name} startup failed:\n{r1.get('stderr')}")
                    r1.pop("markers", None)
                    if i >= a.discard:
                        runs.append(r1)
                peaks = [r["peak_tree_pss_mib"] for r in runs]
                rr[name] = {"runs": runs, "round_median_peak_tree_pss_mib": statistics.median(peaks),
                            "round_median_startup_ms": statistics.median(r["workload"]["startup_ms"] for r in runs)}
                print(f"[startup] x{a.scale} round {rnd + 1} {name}: peak tree PSS {rr[name]['round_median_peak_tree_pss_mib']} MiB, "
                      f"startup {rr[name]['round_median_startup_ms']} ms", flush=True)
            out["rounds"].append(rr)
            a.out.write_text(json.dumps(out, indent=1))
    finally:
        _rmtree(work)
    return out


def cmd_concurrent(a) -> dict:
    """N validations started together, in ONE measured process tree (a launcher and its children)."""
    name, tree = a.variant[0].split("=", 1)
    tree = Path(tree).resolve()
    fixture = (a.fixtures / f"x{a.scale}" / "parquet").resolve()
    work = Path(tempfile.mkdtemp(dir=a.work))
    try:
        gens = [_prepare_generation(tree, fixture, work / f"data{i}") for i in range(a.n)]
        common.wait_quiet()
        res = run_measured(tree, ["_concurrent", *map(str, gens)], {"INSAR_DUCKDB_TEMP_DIR": str(work / "tmp"),
                                                                      **dict(x.split("=", 1) for x in a.env)})
    finally:
        _rmtree(work)
    res.pop("markers", None)
    return {"cmd": "concurrent", "boundary": BOUNDARY, "variant": name, "scale": a.scale, "n": a.n, "env": a.env, **res}


def workload_concurrent(gens: list[str], marker_fd: int) -> dict:
    """Launch one validation process per generation at the same time and wait for all."""
    procs = [subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "_validate", g, "--marker-fd", str(marker_fd)],  # nosec B603  # this interpreter re-running this file on the generations cmd_concurrent prepared; no shell
                              cwd=os.getcwd(), pass_fds=(marker_fd,), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
             for g in gens]
    outs = []
    for p in procs:
        o, e = p.communicate()
        try:
            outs.append(json.loads(o.decode().strip().splitlines()[-1]))
        except (ValueError, IndexError):
            outs.append({"outcome": f"exit {p.returncode}: {e.decode()[-300:]}"})
    return {"outcomes": outs}


BOUNDARY = {"method": "fresh process per run; process-tree PSS sampling (20 ms) via /proc/<pid>/smaps_rollup",
            "cgroup_v2": "unavailable: cgroup2 root owned by root, no systemd user session, sudo requires a password",
            "unique_memory": "sum of PSS over the tree", "rss_sum": "reported, NOT unique (shared pages counted per process)",
            "kernel_memory": "not available per process without a cgroup",
            "limitations": ["peaks shorter than the sampling interval can be missed",
                            "PSS of a page shared with processes outside the tree is divided among them as well"]}


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("generation", "stability", "concurrent", "startup"):
        p = sub.add_parser(name)
        p.add_argument("--fixtures", type=Path, required=True)
        p.add_argument("--variant", action="append", required=True)
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--work", type=Path, default=Path(os.environ.get("BENCH_WORK") or tempfile.gettempdir()))
    g = sub.choices["generation"]
    g.add_argument("--scales", default="1,10,50,100")
    g.add_argument("--rounds", type=int, default=3)
    g.add_argument("--reps", help="scale:discarded:measured,…")
    g.add_argument("--trace", action="store_true", help="tracemalloc (profiling runs only)")
    s = sub.choices["stability"]
    s.add_argument("--scale", type=int, default=1)
    s.add_argument("--warmup", type=int, default=5)
    s.add_argument("--cycles", type=int, default=20)
    s.add_argument("--activate", action="store_true", help="activate the generation first (receipts apply)")
    s.add_argument("--env", action="append", default=[], help="KEY=VALUE for the workload")
    st = sub.choices["startup"]
    st.add_argument("--scale", type=int, default=1)
    st.add_argument("--rounds", type=int, default=3)
    st.add_argument("--reps", type=int, default=10)
    st.add_argument("--discard", type=int, default=1)
    c = sub.choices["concurrent"]
    c.add_argument("--scale", type=int, default=1)
    c.add_argument("--n", type=int, default=2)
    c.add_argument("--env", action="append", default=[], help="KEY=VALUE for the workload")
    for name, args in (("_gen", ("fixture", "work")), ("_stability", ("gen", "warmup", "cycles")), ("_validate", ("gen",))):
        p = sub.add_parser(name)
        for x in args:
            p.add_argument(x)
        p.add_argument("--marker-fd", type=int, required=True)
        p.add_argument("--trace", action="store_true")
    p = sub.add_parser("_startup")
    p.add_argument("--marker-fd", type=int, required=True)
    p = sub.add_parser("_concurrent")
    p.add_argument("gens", nargs="+")
    p.add_argument("--marker-fd", type=int, required=True)
    a = ap.parse_args()
    if a.cmd == "_gen":
        print(json.dumps(workload_generation(Path(a.fixture), Path(a.work), a.marker_fd, a.trace)))
        return 0
    if a.cmd == "_stability":
        print(json.dumps(workload_stability(Path(a.gen), int(a.warmup), int(a.cycles), a.marker_fd)))
        return 0
    if a.cmd == "_validate":
        print(json.dumps(workload_validate(Path(a.gen), a.marker_fd)))
        return 0
    if a.cmd == "_startup":
        print(json.dumps(workload_startup(a.marker_fd)))
        return 0
    if a.cmd == "_concurrent":
        print(json.dumps(workload_concurrent(a.gens, a.marker_fd)))
        return 0
    a.work.mkdir(parents=True, exist_ok=True)
    fds, waited = common.host_lock()
    try:
        res = {"generation": cmd_generation, "stability": cmd_stability, "concurrent": cmd_concurrent,
               "startup": cmd_startup}[a.cmd](a)
        res["lock_wait_s"] = waited
        a.out.write_text(json.dumps(res, indent=1))
    finally:
        for fd in fds:
            fd.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
