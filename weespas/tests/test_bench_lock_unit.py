"""The shared benchmark lock (ops/backup/benchmarks/bench_lock.py) and its enforcement by the benchmark
runner (dr_bench.main): real processes contending for a real flock.

Every test uses its OWN lock file under tmp_path — never the production path, so a real benchmark
running on this host is never blocked or admitted by these tests. The runner's production path is
asserted separately (test_the_runner_uses_the_one_shared_path).
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from PE.ops.backup.benchmarks import bench_lock as BL
from PE.ops.backup.benchmarks import dr_bench as DB


def _holder(lock: Path, *, mode: str = "hold", extra: str = "") -> subprocess.Popen:
    """A separate process that takes the lock, prints READY, then: hold (until stdin closes),
    exit (normally after 'go'), raise (an exception inside the with-block after 'go')."""
    code = textwrap.dedent(f"""
        import sys, time
        from PE.ops.backup.benchmarks import bench_lock as BL
        {extra}
        lock = BL.acquire_benchmark_lock("test holder", {str(lock)!r})
        print("READY", flush=True)
        line = sys.stdin.readline()
        if {mode!r} == "raise":
            try:
                with lock:
                    raise RuntimeError("benchmark failed")
            except RuntimeError:
                print("RAISED", flush=True)
                time.sleep(30)        # still alive: the release came from the with-block, not exit
        elif {mode!r} == "hold":
            time.sleep(30)
        print("DONE", flush=True)
    """)
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    line = p.stdout.readline().strip()
    assert line == "READY", (line, p.stderr.read() if p.poll() is not None else "")
    return p


def _can_acquire(lock: Path) -> bool:
    r = subprocess.run([sys.executable, "-c", textwrap.dedent(f"""
        import sys
        from PE.ops.backup.benchmarks import bench_lock as BL
        try:
            BL.acquire_benchmark_lock("probe", {str(lock)!r}).release()
        except BL.LockHeld:
            sys.exit(75)
    """)], capture_output=True, text=True, timeout=60)
    assert r.returncode in (0, 75), r.stderr
    return r.returncode == 0


def _kill(p: subprocess.Popen) -> None:
    if p.poll() is None:
        p.kill()
    p.wait(timeout=30)


def test_the_runner_uses_the_one_shared_path():
    assert BL.LOCK_PATH == "/tmp/weespas-disaster-recovery-benchmark.lock"
    import inspect
    assert "lock_path or bench_lock.LOCK_PATH" in inspect.getsource(DB.main)
    assert set(DB.HEAVY_COMMANDS) == {"probe", "media", "drills", "dbonly"}


def test_first_acquires_second_is_refused_within_a_second_and_the_first_continues(tmp_path):
    lock = tmp_path / "bench.lock"
    first = _holder(lock, mode="exit")
    try:
        t0 = time.monotonic()
        with pytest.raises(BL.LockHeld, match="another process holds"):
            BL.acquire_benchmark_lock("second", str(lock))
        assert time.monotonic() - t0 < 1.0
        assert first.poll() is None                                  # the first is unaffected
        first.stdin.write("go\n")
        first.stdin.flush()
        assert first.stdout.readline().strip() == "DONE"
        assert first.wait(timeout=30) == 0
    finally:
        _kill(first)
    assert _can_acquire(lock)                                        # released by a normal exit
    assert _can_acquire(lock)                                        # and again: a third process
    assert lock.is_file()                                            # never unlinked


def test_a_killed_holder_releases_the_lock(tmp_path):
    lock = tmp_path / "bench.lock"
    p = _holder(lock)
    assert not _can_acquire(lock)
    os.kill(p.pid, signal.SIGKILL)                                   # a crash: no cleanup code runs
    p.wait(timeout=30)
    assert _can_acquire(lock)


def test_an_exception_inside_the_lock_releases_it_while_the_process_lives(tmp_path):
    lock = tmp_path / "bench.lock"
    p = _holder(lock, mode="raise")
    try:
        p.stdin.write("go\n")
        p.stdin.flush()
        assert p.stdout.readline().strip() == "RAISED"
        assert p.poll() is None                                      # alive, lock released by `with`
        assert _can_acquire(lock)
    finally:
        _kill(p)


@pytest.mark.parametrize("kind", ["symlink", "dangling-symlink", "directory", "fifo", "hardlink"])
def test_an_unsafe_lock_path_is_refused_not_followed(tmp_path, kind):
    lock = tmp_path / "bench.lock"
    target = tmp_path / "target"
    target.write_text("keep")
    if kind == "symlink":
        lock.symlink_to(target)
    elif kind == "dangling-symlink":
        lock.symlink_to(tmp_path / "nowhere")
    elif kind == "directory":
        lock.mkdir()
    elif kind == "fifo":
        os.mkfifo(lock)
    else:
        os.link(target, lock)
    with pytest.raises(BL.LockUnsafe):
        BL.acquire_benchmark_lock("t", str(lock))
    assert target.read_text() == "keep" and not (tmp_path / "nowhere").exists()


def test_without_flock_it_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(BL, "_fcntl", None)
    with pytest.raises(BL.LockUnavailable):
        BL.acquire_benchmark_lock("t", str(tmp_path / "bench.lock"))


# ---- the runner -------------------------------------------------------------------------------------

def _runner_in_process(tmp_path, argv, lock):
    """dr_bench.main in a SEPARATE process with an isolated lock path; returns (rc, stdout, seconds)."""
    code = f"import sys; from PE.ops.backup.benchmarks import dr_bench; sys.exit(dr_bench.main({argv!r}, lock_path={str(lock)!r}))"
    t0 = time.monotonic()
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=str(tmp_path))
    return r.returncode, r.stdout, time.monotonic() - t0, r.stderr


@pytest.mark.parametrize("argv", [["media", "--workload", "W1"], ["drills", "--workload", "W2"],
                                  ["dbonly", "--baseline-root", "/nonexistent"], ["probe"]])
def test_a_refused_runner_creates_nothing_and_overwrites_nothing(tmp_path, argv):
    lock = tmp_path / "bench.lock"
    work = tmp_path / "work"
    work.mkdir()
    out = tmp_path / "result.json"
    out.write_text('{"previous": "evidence"}')
    holder = _holder(lock)
    try:
        t0 = time.monotonic()
        code = (f"import sys, time; t=time.monotonic(); from PE.ops.backup.benchmarks import dr_bench; "
                f"rc = dr_bench.main({argv + ['--work', str(work), '--out', str(out)]!r}, lock_path={str(lock)!r}); "
                f"print('MAIN_SECONDS', time.monotonic() - t); sys.exit(rc)")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
        assert r.returncode == BL.EXIT_LOCK_HELD, r.stdout + r.stderr
        diag = json.loads(r.stdout.splitlines()[0])
        assert diag["status"] == "NOT STARTED" and diag["refused"] == "lock held"
        assert "shared benchmark lock" in diag["error"] and BL.LOCK_PATH == diag["lock_path"]
        main_s = float(r.stdout.split("MAIN_SECONDS")[1])
        assert main_s < 1.0, main_s                                  # refused at once, never waited
        assert os.listdir(work) == []                                # no run dir, fixture, database dir
        assert out.read_text() == '{"previous": "evidence"}'         # report not touched
        assert sorted(os.listdir(tmp_path)) == ["bench.lock", "result.json", "work"]
        assert holder.poll() is None
    finally:
        _kill(holder)
    del t0


def test_light_commands_take_no_lock(tmp_path):
    lock = tmp_path / "bench.lock"
    holder = _holder(lock)
    try:
        for cmd in ("env", "plan"):
            out = tmp_path / f"{cmd}.json"
            rc, stdout, secs, err = _runner_in_process(tmp_path, [cmd, "--work", str(tmp_path), "--out", str(out)], lock)
            assert rc == 0, err
            j = json.loads(out.read_text())
            assert j and (cmd == "plan" or j["lock"].startswith("not taken"))
        assert not [p for p in tmp_path.iterdir() if p.name.startswith("drbench-") or "seq-probe" in p.name]
    finally:
        _kill(holder)


def test_fail_closed_runner_without_flock(tmp_path, monkeypatch):
    monkeypatch.setattr(BL, "_fcntl", None)
    out = tmp_path / "r.json"
    rc = DB.main(["media", "--workload", "W1", "--work", str(tmp_path), "--out", str(out)],
                 lock_path=str(tmp_path / "bench.lock"))
    assert rc == BL.EXIT_LOCK_UNAVAILABLE and not out.exists()
    assert [p.name for p in tmp_path.iterdir()] == []


def test_insufficient_space_refuses_before_creating_anything(tmp_path, monkeypatch):
    monkeypatch.setitem(DB.PEAK_ESTIMATE, "W1", 1 << 62)
    out = tmp_path / "r.json"
    work = tmp_path / "work"
    work.mkdir()
    rc = DB.main(["media", "--workload", "W1", "--work", str(work), "--out", str(out)],
                 lock_path=str(tmp_path / "bench.lock"))
    assert rc == DB.EXIT_NO_SPACE and os.listdir(work) == []
    j = json.loads(out.read_text())
    assert j["status"] == "NOT VERIFIED" and not j["preflight"]["ok"] and "reserve" in j["error"]
    assert _can_acquire(tmp_path / "bench.lock")                     # released after the refusal


_SLOW_BENCH = """
import os, sys, time
from pathlib import Path
from PE.ops.backup.benchmarks import dr_bench as DB
def slow(name, run_dir, iters, pf, guard, owned):
    d = owned.mkdir("fixture")
    (d / "data").write_bytes(b"x" * 4096)
    print("RUNNING", run_dir, flush=True)
    {body}
DB.bench_media = slow
sys.exit(DB.main(["media", "--workload", "W0", "--work", sys.argv[1], "--out", sys.argv[2]], lock_path=sys.argv[3]))
"""


@pytest.mark.parametrize("ending", ["sigterm", "exception", "success"])
def test_the_runner_releases_the_lock_and_cleans_up_however_the_run_ends(tmp_path, ending):
    lock, work, out = tmp_path / "bench.lock", tmp_path / "work", tmp_path / "r.json"
    work.mkdir()
    body = {"sigterm": "time.sleep(60)", "exception": "raise RuntimeError('benchmark exploded')",
            "success": "return {'ok': True}"}[ending]
    p = subprocess.Popen([sys.executable, "-c", _SLOW_BENCH.format(body=body), str(work), str(out), str(lock)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        line = p.stdout.readline()
        assert line.startswith("RUNNING"), p.stderr.read()
        if ending == "sigterm":
            assert not _can_acquire(lock)                            # held while running
            p.send_signal(signal.SIGTERM)
        rc = p.wait(timeout=60)
    finally:
        _kill(p)
    j = json.loads(out.read_text())
    assert _can_acquire(lock)
    assert os.listdir(work) == []                                    # run dir and fixture removed
    assert j["run_dir_removed"] is True and j["cleanup_errors"] == []
    assert {"sigterm": "INTERRUPTED", "exception": "FAILED", "success": "PASS"}[ending] == j["status"]
    assert rc == (0 if ending == "success" else 1)
    assert j["lock"]["acquired"] and j["space"]["reserve_maintained"] and j["space"]["filesystems"]


# ---- identity-checked cleanup and the space guard ---------------------------------------------------

def test_owned_cleanup_never_removes_a_replaced_or_foreign_directory(tmp_path):
    owned = DB.Owned(tmp_path)
    mine = owned.mkdir("fixture")
    mine.rename(tmp_path / "moved-away")
    mine.mkdir()                                                     # same name, a different inode
    (mine / "sentinel").write_text("not ours")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "sentinel").write_text("not ours")
    with pytest.raises(RuntimeError, match="not created by this run"):
        owned.remove(foreign)
    errors = owned.remove_all()
    assert errors and "refusing" in errors[0]                        # reported, never silent
    assert (mine / "sentinel").read_text() == "not ours" and (foreign / "sentinel").exists()
    assert (tmp_path / "moved-away").is_dir()


def test_owned_cleanup_does_not_follow_a_symlink_swapped_in(tmp_path):
    owned = DB.Owned(tmp_path)
    mine = owned.mkdir("fixture")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "sentinel").write_text("keep")
    os.rmdir(mine)
    mine.symlink_to(victim)
    assert owned.remove_all()                                        # refused and reported
    assert (victim / "sentinel").read_text() == "keep"


def test_the_run_directory_is_removed_only_if_it_is_still_ours(tmp_path):
    run = tmp_path / "drbench-x"
    run.mkdir()
    st = run.lstat()
    run.rename(tmp_path / "ours-moved")
    run.mkdir()
    (run / "sentinel").write_text("x")
    assert DB.remove_run_dir(run, (st.st_dev, st.st_ino)).startswith("left")
    assert (run / "sentinel").exists()
    other = tmp_path / "drbench-y"
    other.mkdir()
    st2 = other.lstat()
    (other / "left-behind").write_text("x")
    assert DB.remove_run_dir(other, (st2.st_dev, st2.st_ino)).startswith("left")   # never recursive
    (other / "left-behind").unlink()
    assert DB.remove_run_dir(other, (st2.st_dev, st2.st_ino)) is True


def test_the_space_guard_stops_new_steps_after_a_reserve_breach(tmp_path, monkeypatch):
    g = DB.SpaceGuard(tmp_path, others=[tmp_path], interval=0.05)
    g.check("first", 0)
    monkeypatch.setattr(DB, "free_bytes", lambda p: 5 << 30)        # 5 GiB: below the 10 GiB reserve
    g.start()
    time.sleep(0.3)
    g.stop()
    assert g.breach and g.min == 5 << 30 and not g.report()["reserve_maintained"]
    monkeypatch.setattr(DB, "free_bytes", lambda p: 900 << 30)      # space came back: still refused
    with pytest.raises(DB.SpaceExhausted, match="reserve"):
        g.check("next iteration", 0)


def test_preflight_sums_needs_per_filesystem(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    r = DB.preflight({str(tmp_path / "a"): 3, str(tmp_path / "b"): 4})        # same filesystem
    assert len(r["filesystems"]) == 1 and r["filesystems"][0]["need"] == 7
    assert r["filesystems"][0]["required_with_reserve"] == 7 + DB.RESERVE
