"""A real server (uvicorn, 2 workers) under concurrent, mixed InSAR traffic for a sustained interval:
every response correct (status, generation, byte-identical bundles), and worker memory bounded.
The measured 5- and 10-minute runs are dev/bench/insar_load_bench.py (dev/bench/RESULTS.md)."""
from __future__ import annotations

import os
import subprocess  # nosec B404: starts the app under test with fixed argv
import sys
import threading
import time
from pathlib import Path

import httpx

from ._dataset_helpers import make_generation, template  # noqa: F401 (template is a fixture)

BACKEND = Path(__file__).resolve().parents[1]
DURATION_S = float(os.environ.get("INSAR_SUSTAINED_TEST_SECONDS", "20"))


def _rss_mib(pid: int) -> float:
    total = 0
    for p in [pid, *_children(pid)]:
        try:
            for line in Path(f"/proc/{p}/status").read_text().splitlines():
                if line.startswith("VmRSS"):
                    total += int(line.split()[1])
        except OSError:
            pass
    return total / 1024


def _children(pid: int) -> list[int]:
    out = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if int((d / "stat").read_text().rsplit(")", 1)[1].split()[1]) == pid:
                    out.append(int(d.name))
            except (OSError, IndexError, ValueError):
                pass
    return out


def test_sustained_concurrent_traffic_is_correct_and_memory_bounded(tmp_path, template):
    import socket
    data = tmp_path / "data"
    data.mkdir()
    gen = make_generation(data, template, activate=True)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("INSAR_", "REDIS"))}
    env.update(INSAR_DATA_DIR=str(data), INSAR_ENV="development")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--workers", "2",  # nosec B603
                             "--no-access-log", "--log-level", "warning"], cwd=BACKEND, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(600):
            try:
                if httpx.get(base + "/health/dataset", timeout=1).json().get("data_ready"):
                    break
            except (httpx.HTTPError, ValueError):
                pass
            time.sleep(0.1)
        expected = {c: httpx.get(f"{base}/aoi/{c}/bundle").content for c in ("huruma", "mombasa")}
        urls = ["/aois", "/aoi/huruma/bundle", "/aoi/mombasa/bundle", "/health/dataset", "/risk-summary?aoi=huruma",
                "/buildings?aoi=huruma&minlon=36.870&minlat=-1.250&maxlon=36.876&maxlat=-1.244",
                "/buildings/at-date?aoi=mombasa&minlon=39.664&minlat=-4.064&maxlon=39.670&maxlat=-4.058"
                "&obs_date=2025-06-01", "/buildings/100010/timeseries?aoi=huruma"]
        stop, counts, problems, rss = threading.Event(), {"ok": 0, "shed": 0}, [], []
        lock = threading.Lock()

        def client(i):
            with httpx.Client(base_url=base, timeout=30) as c:
                n = i
                while not stop.is_set():
                    url = urls[n % len(urls)]
                    n += 1
                    r = c.get(url)
                    with lock:
                        if r.status_code == 503 and "overloaded" in r.text:
                            counts["shed"] += 1                      # admission control, by design
                            continue
                        if r.status_code != 200:
                            problems.append((url, r.status_code))
                        elif "/bundle" in url and (r.content != expected[url.split("/")[2]]
                                                   or r.headers["x-dataset-generation"] != gen.name):
                            problems.append((url, "bundle differs"))
                        elif url == "/health/dataset" and r.json()["loaded_generation_id"] != gen.name:
                            problems.append((url, "generation"))
                        else:
                            counts["ok"] += 1
        threads = [threading.Thread(target=client, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        t0 = time.monotonic()
        while time.monotonic() - t0 < DURATION_S:
            rss.append(_rss_mib(proc.pid))
            time.sleep(1)
        stop.set()
        for t in threads:
            t.join()
        assert not problems, problems[:10]
        assert counts["ok"] > 100, counts
        half = rss[len(rss) // 2:]
        assert max(half) <= min(half) * 1.10 + 20, rss                  # no growth while serving
    finally:
        proc.terminate()
        proc.wait(timeout=30)
