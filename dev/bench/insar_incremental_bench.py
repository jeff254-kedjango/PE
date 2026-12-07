"""InSAR incremental-validation benchmark: finalize, stand-alone validation and publication of a NEW
generation under three change scenarios, per variant, per scale, in fresh measured process trees.

    InSAR venv, from the repository root (fixtures: insar_fixture.py + insar_change_fixture.py):
    python dev/bench/insar_incremental_bench.py --fixtures DIR --scales 1,10,50,100 --rounds 3 \
        --variant selA=TREE --variant cur=TREE --variant cand=TREE --variant hist=TREE \
        --reps 1:5:10,10:5:10,50:3:4,100:3:4 --variant-reps hist=1:2 --out FILE

SCENARIOS (the base generation G0 — the scale's fixture, finalized by the variant's own code — is
published before the measured runs and re-activated after each one, untimed):
  A  0 % changed   every AOI carried from G0 byte for byte (Candidate.create carry_aois=all)
  B  one AOI       huruma's four partitions from xK-changed, the other four AOIs carried
  C  100 %         every partition from xK-changed (nothing carried)
Changed artifacts / bytes / rows are reported from the files themselves (per scale).

STAGES of one measured run (markers as in insar_memory_bench.py; 300 ms settle after each):
  prepare   Candidate.create(base='active', carry) + changed partitions copied in
  finalize  Candidate.finalize_timed (its per-stage timings are recorded)
  validate  validate_generation(new generation) STAND-ALONE, BEFORE publication (the base is still
            active: for the candidate, receipts can only come from G0 — scenario semantics hold)
  publish   activate(validated=True)
Then (outside every stage): G0 re-activated, the new generation deleted.

Memory boundary, sampling and fallbacks: exactly insar_memory_bench.py (process-tree PSS, 20 ms).
CPU time: RUSAGE_CHILDREN of this launcher around each run (the workload and all its descendants).
Disk I/O: /proc/<pid>/io of the workload (read_bytes / write_bytes; page-cache hits are not reads).
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import statistics
import subprocess  # nosec B404  # starts the code under test with fixed argv
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import insar_bench_common as common  # noqa: E402
import insar_memory_bench as mb  # noqa: E402

AOIS = mb.AOIS
CHANGED_AOI = "huruma"
SCENARIOS = {"A": (), "B": (CHANGED_AOI,), "C": AOIS}       # AOIs taken from the changed fixture
STAGES = ("prepare", "finalize", "validate", "publish")


class IOMonitor(mb.Monitor):
    """Monitor + the root process's /proc/<pid>/io (last value seen)."""

    def __init__(self, root: int, interval: float = 0.02):
        super().__init__(root, interval)
        self.io: dict = {}

    def run(self):
        t = threading.Thread(target=super().run, daemon=True)
        t.start()
        while not self.stop_ev.is_set():
            try:
                kv = dict(line.split(": ") for line in Path(f"/proc/{self.root}/io").read_text().splitlines())
                self.io = {k: int(v) for k, v in kv.items() if k in ("read_bytes", "write_bytes", "rchar", "wchar")}
            except (OSError, ValueError):
                pass
            self.stop_ev.wait(0.1)
        t.join()


def run_measured(tree: Path, argv: list[str], env_extra: dict | None = None, timeout: float = 7200) -> dict:
    r, w = os.pipe()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("INSAR_", "REDIS"))}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", **(env_extra or {})})
    oom0, swap0 = mb.oom_kills(), mb.swap_free_kb()
    ru0 = resource.getrusage(resource.RUSAGE_CHILDREN)
    t0 = time.monotonic()
    proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *argv, "--marker-fd", str(w)],  # nosec B603  # this interpreter re-running this file; argv is built by cmd_run from the operator's own CLI, no shell
                            cwd=tree, env=env, pass_fds=(w,), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    os.close(w)
    mon = IOMonitor(proc.pid)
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
    ru1 = resource.getrusage(resource.RUSAGE_CHILDREN)
    markers = [json.loads(x) for x in b"".join(chunks).decode().splitlines() if x.strip()]
    res = mb.analyse(mon.samples, markers)
    res.update({"returncode": proc.returncode, "wall_s": round(time.monotonic() - t0, 2),
                "cpu_s": round((ru1.ru_utime - ru0.ru_utime) + (ru1.ru_stime - ru0.ru_stime), 3),
                "io": mon.io, "oom_kills_during": mb.oom_kills() - oom0,
                "host_swap_used_delta_mib": round((swap0 - mb.swap_free_kb()) / 1024, 1),
                "markers": markers})
    try:
        res["workload"] = json.loads(out.decode().strip().splitlines()[-1]) if out.strip() else {}
    except ValueError:
        res["workload"] = {}
    if proc.returncode:
        res["stderr"] = err.decode()[-3000:]
    return res


# ---- the workload (fresh process, in the variant's backend tree) ------------------------------------

def _rm_generation(d: Path) -> None:
    import shutil
    for root, dirs, files in os.walk(d):
        os.chmod(root, 0o755)  # nosec B103  # the benchmark's own sealed scratch generation, before deleting it
    shutil.rmtree(d, ignore_errors=True)


def workload_scenario(base_fx: Path, changed_fx: Path, data: Path, scenario: str, marker_fd: int) -> dict:
    import contextlib
    import io
    import shutil
    sys.path.insert(0, os.getcwd())
    from scripts import aois, datasets as ds

    def stage(name, fn):
        mb._mark(marker_fd, name, "enter")
        with contextlib.redirect_stdout(io.StringIO()):
            r = fn()
        mb._mark(marker_fd, name, "exit")
        time.sleep(0.3)
        mb._mark(marker_fd, name, "settled")
        return r
    changed = SCENARIOS[scenario]
    carry = [a for a in AOIS if a not in changed]
    g0 = ds.read_pointer(data)["generation_id"]
    st: dict = {}

    def prepare():
        c = ds.Candidate.create(data, base="active", carry_aois=carry)
        for t in ds.TABLES:
            for a in changed:
                shutil.copytree(changed_fx / t / f"aoi={a}", c.parquet_dir / t / f"aoi={a}",
                                copy_function=shutil.copyfile)
        st["c"] = c
    stage("prepare", prepare)
    entries = {a: ds.seeded_entry(aois.by_code(a), "synthetic") for a in changed}
    timings: dict = {}
    stage("finalize", lambda: timings.update(st["c"].finalize_timed(producer={"tool": "insar_incremental_bench"},
                                                                     aoi_entries=entries or None)))
    vrep: dict = {}

    def validate():
        try:
            ds.validate_generation(st["c"].dir, report=vrep)
        except TypeError:                                   # 7d30e6f: no report parameter
            ds.validate_generation(st["c"].dir)
    stage("validate", validate)
    stage("publish", lambda: ds.activate(data, st["c"].dir, validated=True, reason="bench"))
    # untimed reset: G0 active again, the new generation gone
    with contextlib.redirect_stdout(io.StringIO()):
        ds.activate(data, g0, validated=True, reason="bench-reset")
    _rm_generation(st["c"].dir)
    out = {"finalize_timings_ms": {k: round(v, 1) for k, v in timings.items()},
           "plan": st["c"].plan.as_dict() if getattr(st["c"], "plan", None) is not None else None,
           "finalize_receipts": getattr(st["c"], "validation_report", None),
           "validate_receipts": vrep.get("receipts"), "validate_plan": vrep.get("plan")}
    return out


def _setup_base(tree: Path, fixture: Path, data: Path) -> str:
    code = f"""
import sys, shutil, contextlib, io; sys.path.insert(0, '.')
from pathlib import Path
from scripts import datasets as ds, aois
fx, d = Path({str(fixture)!r}), Path({str(data)!r})
with contextlib.redirect_stdout(io.StringIO()):
    c = ds.Candidate.create(d, base=None)
    for t in ds.TABLES:
        shutil.copytree(fx / t, c.parquet_dir / t, copy_function=shutil.copyfile, dirs_exist_ok=True)
    c.finalize(producer={{"tool": "insar_incremental_bench"}}, aoi_entries={{a: ds.seeded_entry(aois.by_code(a), "synthetic") for a in {AOIS!r}}})
    ds.activate(d, c.dir, validated=True, reason="bench-base")
print(c.dir.name)
"""
    r = subprocess.run([sys.executable, "-c", code], cwd=tree, capture_output=True, text=True, check=True)  # nosec B603  # this interpreter running the snippet above; the two paths are embedded with repr(), no shell
    return r.stdout.strip().splitlines()[-1]


def scenario_accounting(fx: Path, cfx: Path) -> dict:
    """Actually changed artifacts / bytes / rows of each scenario (from the files, not assumed)."""
    import hashlib
    import pyarrow.parquet as pq
    out = {}
    tot = {"artifacts": 0, "bytes": 0, "rows": 0}
    per = {}
    for t in ("buildings", "subsidence", "env_index", "coh_series"):
        for a in AOIS:
            p, q = fx / t / f"aoi={a}" / "data.parquet", cfx / t / f"aoi={a}" / "data.parquet"
            rows = pq.ParquetFile(q).metadata.num_rows
            diff = hashlib.sha256(p.read_bytes()).digest() != hashlib.sha256(q.read_bytes()).digest()
            per[(t, a)] = (diff, q.stat().st_size, rows)
            tot["artifacts"] += 1
            tot["bytes"] += p.stat().st_size
            tot["rows"] += pq.ParquetFile(p).metadata.num_rows
    for s, changed in SCENARIOS.items():
        ch = [(k, v) for k, v in per.items() if k[1] in changed and v[0]]
        out[s] = {"changed_aois": list(changed), "changed_artifacts": len(ch),
                  "changed_bytes": sum(v[1] for _, v in ch), "changed_rows": sum(v[2] for _, v in ch),
                  "data_artifacts": tot["artifacts"], "data_bytes_base": tot["bytes"], "data_rows": tot["rows"],
                  "changed_bytes_pct": round(100 * sum(v[1] for _, v in ch) / tot["bytes"], 1)}
    return out


def cmd_run(a) -> dict:
    variants = {k: Path(v).resolve() for k, v in (x.split("=", 1) for x in a.variant)}
    reps = {}
    for spec in a.reps.split(","):
        s, w, m = (int(x) for x in spec.split(":"))
        reps[s] = (w, m)
    vreps = {}
    for spec in a.variant_reps:
        name, wm = spec.split("=", 1)
        w, m = (int(x) for x in wm.split(":"))
        vreps[name] = (w, m)
    scenarios = [s for s in a.scenarios.split(",")]
    out = {"cmd": "incremental", "boundary": mb.BOUNDARY, "env": common.env_record(),
           "variants": {k: str(v) for k, v in variants.items()}, "variant_reps": vreps, "scales": {}}
    names = list(variants)
    for scale in [int(s) for s in a.scales.split(",")]:
        fx = (a.fixtures / f"x{scale}" / "parquet").resolve()
        cfx = (a.fixtures / f"x{scale}-changed" / "parquet").resolve()
        work = Path(tempfile.mkdtemp(dir=a.work))
        res = {"fixture": json.loads((fx.parent / "fixture.json").read_text()),
               "scenario_accounting": scenario_accounting(fx, cfx), "reps": reps.get(scale), "rounds": []}
        try:
            datas = {}
            for name, tree in variants.items():
                d = work / f"data-{name}"
                datas[name] = (d, _setup_base(tree, fx, d))
            for rnd in range(a.rounds):
                rr = {}
                for sc in scenarios:
                    order = names[rnd % len(names):] + names[:rnd % len(names)]
                    for name in order:
                        w, m = vreps.get(name, reps.get(scale, (1, 3)))
                        w = w if rnd == 0 else 0                  # warm-ups: once, before round 1
                        runs = []
                        for i in range(w + m):
                            quiet = common.wait_quiet()
                            f = common.Foreign().start()
                            r1 = run_measured(variants[name], ["_scenario", str(fx), str(cfx), str(datas[name][0]), sc],
                                              {"INSAR_DUCKDB_TEMP_DIR": str(work / "duckdb-tmp")})
                            r1["foreign_cores"], r1["foreign_before"], r1["warmup"] = f.cores(), quiet, i < w
                            r1.pop("markers", None)
                            if r1["returncode"]:
                                raise SystemExit(f"{name} x{scale} {sc} failed:\n{r1.get('stderr')}")
                            runs.append(r1)
                        meas = [r for r in runs if not r["warmup"]]
                        rr.setdefault(sc, {})[name] = {"runs": runs}
                        if meas:
                            md = {st: statistics.median(r["stages"][st]["seconds"] * 1000 for r in meas) for st in STAGES}
                            pk = statistics.median(r["peak_tree_pss_mib"] for r in meas)
                            print(f"[incr] x{scale} r{rnd + 1} {sc} {name}: finalize {md['finalize']:.0f} validate "
                                  f"{md['validate']:.0f} publish {md['publish']:.0f} ms, peak {pk} MiB", flush=True)
                res["rounds"].append(rr)
                out["scales"][str(scale)] = res
                a.out.write_text(json.dumps(out))
        finally:
            mb._rmtree(work)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--fixtures", type=Path, required=True)
    p.add_argument("--variant", action="append", required=True)
    p.add_argument("--variant-reps", action="append", default=[], help="name=warmups:measured_per_round")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--work", type=Path, default=Path(os.environ.get("BENCH_WORK") or tempfile.gettempdir()))
    p.add_argument("--scales", default="1,10,50,100")
    p.add_argument("--scenarios", default="A,B,C")
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--reps", default="1:5:10,10:5:10,50:3:4,100:3:4", help="scale:warmups:measured_per_round,…")
    w = sub.add_parser("_scenario")
    for x in ("base_fx", "changed_fx", "data", "scenario"):
        w.add_argument(x)
    w.add_argument("--marker-fd", type=int, required=True)
    a = ap.parse_args()
    if a.cmd == "_scenario":
        print(json.dumps(workload_scenario(Path(a.base_fx), Path(a.changed_fx), Path(a.data), a.scenario, a.marker_fd),
                         default=str))
        return 0
    a.work.mkdir(parents=True, exist_ok=True)
    fds, waited = common.host_lock()
    try:
        res = cmd_run(a)
        res["lock_wait_s"] = waited
        a.out.write_text(json.dumps(res))
    finally:
        for fd in fds:
            fd.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
