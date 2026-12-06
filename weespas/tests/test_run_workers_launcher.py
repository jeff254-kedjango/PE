"""scripts/run_workers.sh — the four Celery pools under one launcher, as a supervisor runs it.

Found with real workers (dev/e2e/celery_worker_check.py, M7 §12): the script ended in a bare `wait`, so a
SIGTERM to it (systemd / supervisord / `docker stop` signal the launcher's PID) killed only the shell and left
all four worker pools running as orphans, still consuming; and a pool that exited (e.g. refusing to start on a
wrong database credential) went unnoticed while the launcher kept running. A stand-in `celery` on PATH
records what the launcher does with its pools — no broker needed.
"""
from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_workers.sh"

FAKE_CELERY = r"""#!/usr/bin/env bash
q=""; prev=""
for a in "$@"; do [ "$prev" = "-Q" ] && q="$a"; prev="$a"; done
echo "start $$ $q" >> "$FAKE_CELERY_LOG"
if [ -n "${FAKE_CELERY_FAIL_QUEUE:-}" ] && [ "$q" = "$FAKE_CELERY_FAIL_QUEUE" ]; then sleep 0.5; exit 3; fi
trap 'echo "term $$ $q" >> "$FAKE_CELERY_LOG"; exit 0' TERM
while :; do sleep 0.05; done
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:   # a zombie (exited, not yet reaped by its parent) is not running
        return Path(f"/proc/{pid}/stat").read_text().split(") ")[1][0] != "Z"
    except (OSError, IndexError):
        return False


@pytest.fixture
def launcher(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "celery").write_text(FAKE_CELERY)
    (bindir / "celery").chmod(0o755)
    log = tmp_path / "celery.log"
    log.touch()
    procs = []

    def start(**env):
        p = subprocess.Popen(["bash", str(SCRIPT)], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                             env={"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path),
                                  "FAKE_CELERY_LOG": str(log), **env})
        procs.append(p)
        deadline = time.time() + 10
        while time.time() < deadline and log.read_text().count("start ") < 4:
            time.sleep(0.05)
        return p

    def lines(kind):
        return [ln.split(" ", 2) for ln in log.read_text().splitlines() if ln.startswith(kind + " ")]

    yield start, lines
    for p in procs:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait(5)


def test_sigterm_to_the_launcher_stops_every_pool(launcher):
    start, lines = launcher
    p = start()
    pools = {int(pid): q for _, pid, q in lines("start")}
    assert sorted(pools.values()) == ["analytics", "auth", "feeds", "media,default"]

    p.send_signal(signal.SIGTERM)          # the supervisor signals the launcher's PID only
    assert p.wait(10) == 0
    assert {int(pid) for _, pid, _ in lines("term")} == set(pools)
    assert not [pid for pid in pools if _alive(pid)], "orphaned worker pools"


def test_a_pool_that_exits_stops_the_others_and_fails_the_launcher(launcher):
    start, lines = launcher
    p = start(FAKE_CELERY_FAIL_QUEUE="auth")
    assert p.wait(10) == 3
    pools = {int(pid): q for _, pid, q in lines("start")}
    assert {q for _, _, q in lines("term")} == {"analytics", "feeds", "media,default"}
    assert not [pid for pid in pools if _alive(pid)]
    assert "a worker pool exited (status 3)" in p.stderr.read()
