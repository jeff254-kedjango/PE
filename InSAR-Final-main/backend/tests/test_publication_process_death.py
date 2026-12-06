"""Publication of a dataset generation survives the REAL death of the publishing process (M7 hardening, 2026-12-06).

tests/test_publication_recovery.py injects failures in-process (a BaseException at each `datasets._checkpoint`): its
`finally` blocks still run and the lock is released by Python. Here the publisher is a separate OS process
(`datasets.activate`, the production function, in the insar virtualenv), stopped at a stage and killed with SIGKILL
from this test — no `finally`, no flush, no unlock but the kernel's. Recovery then runs as the real CLI
(`python -m scripts.datasets recover`) in another process. The stop point is the only instrumentation (a
`_checkpoint` that sleeps until the kill); every file and lock is real.

Invariants after the kill and after recovery: the pointer is old or new, never anything else; the previously active
generation is intact and valid whenever the new one did not become active; one resolution per publication in the
audit log; a lock left by the dead process does not block. SYNTHETIC generations only (tests/_dataset_helpers.py).
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts import datasets

from ._dataset_helpers import make_generation, template  # noqa: F401 (template is a fixture)
from .test_publication_recovery import assert_coherent, resolutions

BACKEND = Path(__file__).resolve().parents[1]

CHILD = r"""
import os, sys, time
from pathlib import Path
from scripts import datasets
stage, marker, gen = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
def checkpoint(name):
    if name == stage:
        marker.write_text(str(os.getpid()))
        while True:
            time.sleep(1)
datasets._checkpoint = checkpoint
datasets.activate(None, gen)
"""

# stage → which generation is active after recovery ("old" / "new")
STAGES = [("intent:write", "old"), ("pointer:before-replace", "old"), ("pointer:after-replace", "new"),
          ("commit:before", "new"), ("audit:write", "new"), ("audit:fsync", "new"), ("clear:before", "new")]


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    return d


def _env(data: Path) -> dict:
    return {**os.environ, "INSAR_DATA_DIR": str(data), "PYTHONPATH": str(BACKEND)}


def _spawn(data: Path, stage: str, marker: Path, gen: Path) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", CHILD, stage, str(marker), str(gen)], cwd=str(BACKEND),
                            env=_env(data), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _wait_and_kill(p: subprocess.Popen, marker: Path, timeout: float = 120.0) -> None:
    end = time.monotonic() + timeout
    while not marker.exists():
        if p.poll() is not None:
            pytest.fail(f"the publisher ended (rc={p.returncode}) before its stop point: {p.communicate()}")
        if time.monotonic() > end:
            p.kill()
            pytest.fail("the publisher did not reach its stop point")
        time.sleep(0.02)
    assert p.poll() is None
    os.kill(p.pid, signal.SIGKILL)
    p.communicate(timeout=60)
    assert p.returncode == -signal.SIGKILL


def _cli(data: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "scripts.datasets", *args], cwd=str(BACKEND), env=_env(data),
                          capture_output=True, text=True, timeout=300)


@pytest.mark.parametrize("stage, after", STAGES, ids=[s for s, _ in STAGES])
def test_sigkill_of_the_publisher_at_every_stage_is_recovered_by_the_cli(data, template, tmp_path, stage, after):
    a = make_generation(data, template, activate=True)
    b = make_generation(data, template)
    a_manifest = (a / "manifest.json").read_bytes()
    marker = tmp_path / "stopped"
    _wait_and_kill(_spawn(data, stage, marker, b), marker)
    # straight after the death: the pointer is complete and names the old or the new generation
    ptr = json.loads((data / datasets.POINTER).read_text())
    assert ptr["generation_id"] in (a.name, b.name)
    assert (a / "manifest.json").read_bytes() == a_manifest              # the previous active generation untouched
    datasets.validate_generation(a)
    # the dead process's lock does not block the recovery (flock dies with its holder)
    r = _cli(data, "recover")
    assert r.returncode == 0, r.stderr
    expect = {"old": a, "new": b}[after]
    assert_coherent(data, expect)
    assert all(len(v) == 1 for v in resolutions(data).values())
    st = _cli(data, "status")
    assert st.returncode == 0, st.stdout + st.stderr
    assert json.loads(st.stdout)["active"]["generation_id"] == expect.name


def test_concurrent_publishing_processes_leave_one_coherent_state(data, template):
    a = make_generation(data, template, activate=True)
    gens = [make_generation(data, template) for _ in range(4)]
    procs = [subprocess.Popen([sys.executable, "-m", "scripts.datasets", "activate", g.name], cwd=str(BACKEND),
                              env=_env(data), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for g in gens]
    outs = [p.communicate(timeout=300) for p in procs]
    rcs = [p.returncode for p in procs]
    assert set(rcs) <= {0, 1} and 0 in rcs, outs
    for rc, (_, err) in zip(rcs, outs):
        if rc == 1:
            assert "another publication is in progress" in err, err   # refused, never half-done
    ptr = datasets.read_pointer(data)
    winners = {g.name for g, rc in zip(gens, rcs) if rc == 0}
    assert ptr["generation_id"] in winners
    assert_coherent(data, datasets.generation_dir(data, ptr["generation_id"]))
    commits = [r for r in datasets.read_audit_log(data)[0] if r.get("event", "commit") == "commit"]
    assert {c["generation_id"] for c in commits} == {a.name} | winners
