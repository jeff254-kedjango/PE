"""scripts/beat_leader.py — beat runs in the process that keeps renewing its leader lease.

Found with two real beat replicas (dev/e2e/celery_worker_check.py, M7 §12): run_beat.sh took the lease in a
`python -` process that exited before `exec celery beat`, so nothing renewed it; 60 s later the standby
replica acquired it and both beats fired every schedule entry.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from PE.weespas.core.celery_app import celery_app
from PE.weespas.scripts import beat_leader
from PE.weespas.services import celery_helpers


def test_beat_runs_while_the_same_process_renews_the_lease(monkeypatch):
    renewals = []
    monkeypatch.setattr(celery_helpers, "acquire_beat_lease", lambda: True)
    monkeypatch.setattr(celery_helpers, "renew_beat_lease", lambda: renewals.append(time.time()) or True)
    monkeypatch.setattr(beat_leader, "RENEW_S", 0.01)
    seen = {}

    def fake_start(argv):
        time.sleep(0.2)                     # beat running: the lease must be renewed meanwhile
        seen["argv"] = argv
        seen["renewals"] = len(renewals)
        seen["thread"] = any(t.name == "beat-lease" and t.is_alive() for t in threading.enumerate())
        return 0

    monkeypatch.setattr(celery_app, "start", fake_start)
    assert beat_leader.main(["-s", "/tmp/x", "--loglevel=info"]) == 0
    assert seen["argv"] == ["beat", "-s", "/tmp/x", "--loglevel=info"]
    assert seen["thread"] and seen["renewals"] >= 3


def test_a_standby_waits_until_it_gets_the_lease():
    answers = iter([False, False, True])
    sleeps = []
    beat_leader.wait_for_leadership(lambda: next(answers), sleep=sleeps.append, out=lambda *a, **k: None)
    assert sleeps == [beat_leader.RETRY_S, beat_leader.RETRY_S]


def test_a_leader_that_loses_the_lease_exits():
    class Exited(Exception):
        pass

    def exit_(code):
        raise Exited(code)

    answers = iter([True, False])
    try:
        beat_leader.keep_leadership(lambda: next(answers), sleep=lambda s: None, exit_=exit_,
                                    out=lambda *a, **k: None)
    except Exited as e:
        assert e.args == (1,)
    else:
        raise AssertionError("did not exit")


def test_run_beat_sh_runs_beat_through_the_lease_holder():
    script = (Path(__file__).resolve().parents[1] / "scripts" / "run_beat.sh").read_text()
    code = [ln.strip() for ln in script.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    assert any(ln.startswith("exec python -m PE.weespas.scripts.beat_leader") for ln in code)
    assert not any(ln.startswith(("exec celery", "celery ", "python -")) for ln in code)
