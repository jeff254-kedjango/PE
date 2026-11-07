"""Alert drill: how long from a real failure of the Weespas API to an alert at the webhook?

    weespas venv:  python dev/e2e/alert_drill.py --trials 3 [--interval 30 --failures 2]

A throwaway stack on free localhost ports: the REAL Weespas API (uvicorn, APP_ENV=test, SQLite) and
a private redis-server, a webhook receiver (records arrival time of each POST), and ops/monitoring/
probe.py running its production defaults (30 s interval, alert after 2 consecutive failures, 5 s
timeout) against GET /health/ready. Per trial, two failures are injected and timed:

  process-killed   SIGKILL the API (a crash / OOM kill): connection refused
  redis-killed     SIGKILL redis-server: the API stays up and answers 503 (redis unavailable)

detection+delivery = injection → the FIRING alert received by the webhook (end to end, the real
notification path up to the receiver); resolution = recovery → RESOLVED received. JSON report on
stdout. Hosted delivery (Slack / PagerDuty / SMS) is NOT part of this: that needs the hosted
destinations (docs/production-readiness/REPORT.md).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import signal
import socket
import statistics
import subprocess  # nosec B404: starts the throwaway API and redis-server with fixed argv
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Sink:
    def __init__(self):
        self.events: list[tuple[float, dict]] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                outer.events.append((time.time(), body))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_a):
                pass
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/hook"

    def wait(self, status: str, after: float, timeout: float) -> float | None:
        end = time.time() + timeout
        while time.time() < end:
            for t, e in self.events:
                if e["status"] == status and t >= after:
                    return t
            time.sleep(0.05)
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--interval", type=float, default=30)
    ap.add_argument("--failures", type=int, default=2)
    a = ap.parse_args()
    # Import THIS checkout as `PE` through a private symlink — never whatever `PE/` sits next to it.
    work = Path(tempfile.mkdtemp(prefix="pe-alert-"))
    root = work / "root"
    root.mkdir()
    (root / "PE").symlink_to(REPO)
    sys.path.insert(0, str(root))
    from PE.ops.monitoring import probe
    api_port, redis_port = _port(), _port()
    env = {**os.environ, "PYTHONPATH": str(root), "APP_ENV": "test", "SECRET_KEY": secrets.token_urlsafe(48),
           "DATABASE_URL": f"sqlite:///{work}/drill.sqlite3", "REDIS_URL": f"redis://127.0.0.1:{redis_port}/0",
           "LEGACY_STORE_FENCE_ON_STARTUP": "false", "PYTHONDONTWRITEBYTECODE": "1"}
    procs: dict[str, subprocess.Popen] = {}

    def start_redis():
        procs["redis"] = subprocess.Popen(["redis-server", "--port", str(redis_port), "--bind", "127.0.0.1",  # nosec B603 B607
                                           "--save", "", "--appendonly", "no", "--dir", str(work)],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def start_api():
        procs["api"] = subprocess.Popen([sys.executable, "-m", "uvicorn", "PE.weespas.main:app", "--port",  # nosec B603
                                         str(api_port), "--no-access-log"], env=env, cwd=str(work),
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def kill(name):
        procs[name].send_signal(signal.SIGKILL)
        procs[name].wait()

    sink = Sink()
    os.environ["PE_DRILL_WEBHOOK"] = sink.url
    cfg = {**probe.DEFAULTS, "interval_s": a.interval, "failures_before_alert": a.failures,
           "webhooks": [{"url_env": "PE_DRILL_WEBHOOK"}],
           "checks": [{"name": "weespas-ready", "kind": "http", "url": f"http://127.0.0.1:{api_port}/health/ready",
                       "runbook": "ops/RUNBOOKS.md#weespas-not-ready"}]}
    state: dict = {}
    stop = threading.Event()

    def probe_loop():                   # exactly what `probe --loop` does, in a thread
        while not stop.is_set():
            probe.run_cycle(cfg, state, emit=lambda *_: None)
            stop.wait(cfg["interval_s"])

    report = {"config": {"interval_s": a.interval, "failures_before_alert": a.failures,
                         "timeout_s": cfg["timeout_s"]}, "trials": []}
    try:
        start_redis()
        start_api()
        for _ in range(200):
            if probe.check_http(cfg["checks"][0], time.time())[0]:
                break
            time.sleep(0.1)
        else:
            raise SystemExit("the API never became ready")
        threading.Thread(target=probe_loop, daemon=True).start()
        time.sleep(1)
        bound = a.interval * (a.failures + 1) + cfg["timeout_s"] + 10
        for n in range(a.trials):
            for scenario, victim, restart in (("process-killed", "api", start_api), ("redis-killed", "redis", start_redis)):
                t_fail = time.time()
                kill(victim)
                t_alert = sink.wait("firing", t_fail, bound)
                restart()
                t_back = time.time()
                t_res = sink.wait("resolved", t_back, bound + 30)
                report["trials"].append({
                    "trial": n + 1, "scenario": scenario,
                    "detect_and_deliver_s": None if t_alert is None else round(t_alert - t_fail, 2),
                    "resolution_s": None if t_res is None else round(t_res - t_back, 2)})
                print(json.dumps(report["trials"][-1]), flush=True)
                time.sleep(2)
    finally:
        stop.set()
        for p in procs.values():
            if p.poll() is None:
                p.kill()
        sink.httpd.shutdown()
        shutil.rmtree(work, ignore_errors=True)
    d = [t["detect_and_deliver_s"] for t in report["trials"] if t["detect_and_deliver_s"] is not None]
    report["summary"] = {"alerts_delivered": f"{len(d)}/{len(report['trials'])}",
                         "detect_and_deliver_max_s": max(d) if d else None,
                         "detect_and_deliver_median_s": statistics.median(d) if d else None,
                         "bound_s": a.interval * a.failures + cfg["timeout_s"]}
    print(json.dumps(report, indent=1))
    return 0 if len(d) == len(report["trials"]) else 1


if __name__ == "__main__":
    sys.exit(main())
