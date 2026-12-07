"""Shared helpers of the InSAR dataset / serving benchmarks (insar_scale_bench.py, insar_load_bench.py).

Host discipline, as in product_bench.py (dev/bench/RESULTS.md §3): every campaign takes the host-wide
benchmark locks; a measurement starts only when processes OUTSIDE it use < QUIET_CPU cores, and one
that ran while they used > DISTURBED_CPU cores is re-run (up to MAX_ATTEMPTS, then kept and flagged).
"""
from __future__ import annotations

import fcntl
import json
import math
import os
import platform
import resource
import socket
import statistics
import sys
import time
from pathlib import Path

LOCK_PATHS = ["/tmp/pe-host-bench.lock", "/tmp/pe-bench-host.lock"]  # nosec B108  # fixed names on purpose (host-wide lock shared with product_bench.py); host_lock opens them O_NOFOLLOW
QUIET_CPU, DISTURBED_CPU, MAX_ATTEMPTS = 1.3, 1.5, 3
_HZ = os.sysconf("SC_CLK_TCK")


def host_lock():
    if os.environ.get("BENCH_LOCK_HELD") == "1":
        return [], 0.0
    fds, t0 = [], time.monotonic()
    for path in LOCK_PATHS:
        fd = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o666), "a+")
        fcntl.flock(fd, fcntl.LOCK_EX)
        fds.append(fd)
    fds[-1].seek(0)
    fds[-1].truncate()
    fds[-1].write(json.dumps({"pid": os.getpid(), "argv": sys.argv, "since": time.time()}))
    fds[-1].flush()
    return fds, round(time.monotonic() - t0, 1)


def host_busy_seconds() -> float:
    """CPU-seconds the whole host spent busy (all cores) since boot."""
    f = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
    v = [int(x) for x in f]
    idle = v[3] + (v[4] if len(v) > 4 else 0)
    return (sum(v[:8]) - idle) / _HZ


def children_cpu() -> float:
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


def self_cpu() -> float:
    r = resource.getrusage(resource.RUSAGE_SELF)
    return r.ru_utime + r.ru_stime


def pid_cpu_seconds(pid: int) -> float:
    try:
        f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return (int(f[11]) + int(f[12])) / _HZ
    except (OSError, IndexError, ValueError):
        return 0.0


class Foreign:
    """Cores used by processes outside `own` (callable returning own CPU-seconds) over an interval."""

    def __init__(self, own=lambda: self_cpu() + children_cpu()):
        self.own = own

    def start(self):
        self.t, self.h, self.o = time.monotonic(), host_busy_seconds(), self.own()
        return self

    def cores(self) -> float:
        wall = max(1e-6, time.monotonic() - self.t)
        return round(max(0.0, (host_busy_seconds() - self.h) - (self.own() - self.o)) / wall, 2)


def wait_quiet(max_wait: float = 600.0, sample: float = 2.0) -> float:
    t0 = time.monotonic()
    while True:
        f = Foreign().start()
        time.sleep(sample)
        c = f.cores()
        if c < QUIET_CPU or time.monotonic() - t0 > max_wait:
            return c


def cpu_probe_ms() -> float:
    """Median of 5 timings of a fixed pure-Python loop (~25 ms on the dev host when cool)."""
    out = []
    for _ in range(5):
        t0 = time.perf_counter()
        x = 0
        for i in range(400_000):
            x += i
        out.append((time.perf_counter() - t0) * 1000)
    return round(statistics.median(out), 2)


def pct(xs, p: float) -> float:
    xs = sorted(xs)
    if not xs:
        return float("nan")
    k = max(0, min(len(xs) - 1, int(math.ceil(p / 100 * len(xs))) - 1))
    return xs[k]


def summ(xs) -> dict:
    """n, median, min, max always; P95 only with ≥ 100 observations, P99 only with ≥ 1,000
    (otherwise the percentile is NOT VERIFIED and absent)."""
    xs = [x for x in xs if x is not None and not (isinstance(x, float) and math.isnan(x))]
    if not xs:
        return {"n": 0}
    out = {"n": len(xs), "median": round(statistics.median(xs), 3), "min": round(min(xs), 3),
           "max": round(max(xs), 3)}
    out["p50"] = round(pct(xs, 50), 3)
    if len(xs) >= 100:
        out["p95"] = round(pct(xs, 95), 3)
    if len(xs) >= 1000:
        out["p99"] = round(pct(xs, 99), 3)
    return out


def proc_status(pid: int | str = "self") -> dict:
    out = {}
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            k, _, v = line.partition(":")
            if k in ("VmRSS", "VmHWM", "Threads"):
                out[k] = int(v.split()[0])
    except OSError:
        pass
    return out


def reset_peak_rss() -> None:
    """Reset VmHWM (Linux ≥ 4.0) so the next reading is the peak of what follows."""
    try:
        Path("/proc/self/clear_refs").write_text("5")
    except OSError:
        pass


def peak_rss_mib() -> float:
    return round(proc_status().get("VmHWM", 0) / 1024, 1)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def du(path: Path) -> int:
    total = 0
    for root, dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def env_record() -> dict:
    def meminfo(key):
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith(key):
                return round(int(line.split()[1]) / 2**20, 1)
    cpu = next((l.split(":", 1)[1].strip() for l in Path("/proc/cpuinfo").read_text().splitlines()
                if l.startswith("model name")), platform.processor())
    import importlib
    vers = {}
    for m in ("duckdb", "pyarrow", "shapely", "numpy", "fastapi", "uvicorn", "httpx"):
        try:
            vers[m] = importlib.import_module(m).__version__
        except Exception:
            vers[m] = None
    return {"cpu": cpu, "nproc": os.cpu_count(), "ram_gib": meminfo("MemTotal"), "os": platform.platform(),
            "python": platform.python_version(), "versions": vers, "loadavg": os.getloadavg(),
            "cpu_probe_ms": cpu_probe_ms()}


def tcp_established(port: int) -> int:
    """Established TCP connections whose LOCAL port is `port` (the server side)."""
    n = 0
    for f in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            for line in Path(f).read_text().splitlines()[1:]:
                parts = line.split()
                if parts[3] == "01" and int(parts[1].rsplit(":", 1)[1], 16) == port:
                    n += 1
        except OSError:
            pass
    return n


def process_tree(root: int) -> list[int]:
    kids: dict[int, list[int]] = {}
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                ppid = int((d / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
            kids.setdefault(ppid, []).append(int(d.name))
    out, todo = [], [root]
    while todo:
        p = todo.pop()
        out.append(p)
        todo += kids.get(p, [])
    return out


def open_fds(pid: int) -> int:
    try:
        return len(os.listdir(f"/proc/{pid}/fd"))
    except OSError:
        return 0


_SMAPS_FIELDS = ("Rss", "Pss", "Pss_Anon", "Pss_File", "Pss_Shmem", "Swap")


def smaps(pid: int) -> dict | None:
    """kB from /proc/<pid>/smaps_rollup: Rss, Pss (+ anon / file / shmem split), Swap."""
    try:
        out = {}
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()[1:]:
            k, _, v = line.partition(":")
            if k in _SMAPS_FIELDS:
                out[k] = int(v.split()[0])
        return out
    except (OSError, ValueError, IndexError):
        return None
