"""The lock a measured M5 run holds for as long as it runs: the Stage II importer comparison (compare_import.py
without --import-arg) and the full-scale evidence import (import_benchmark.py --full).

Why. Both are multi-hour, disk- and memory-heavy runs whose figures mean nothing — and which have exhausted the disk
before — if anything else heavy runs beside them. The runbooks ask the operator to check with `pgrep`. That check
cannot be relied on: on this development host each engineering session runs in its own PID namespace (and with its
own /tmp), so one session sees neither the processes nor the /tmp lock of another. Two sessions could each find "no
importer running" and start at the same moment (found 2026-12-01).

What. Two exclusive, non-blocking flock(2) locks, both through ops/backup/benchmarks/bench_lock.py (loaded from its
file: this module, like the comparison driver, imports nothing of the package under measurement):

  1. HOST lock   ~/.local/share/pe-host-locks/heavy-workload.lock — a path every session of this user sees, whatever
                 its PID namespace or /tmp. flock is held by the kernel on the inode: it works across namespaces, and
                 it is released when the holder exits, crashes or is killed.
  2. SUITE lock  bench_lock.LOCK_PATH (/tmp/weespas-disaster-recovery-benchmark.lock) — the lock the disk-heavy test
                 suites (twin/tests, weespas/tests/postgres) and the disaster-recovery benchmarks already take, so a
                 measured run and one of those never overlap inside a session either.

A run that cannot take both is REFUSED before it creates a cluster or writes a report (exit status 75, EX_TEMPFAIL:
retry when the other run has ended; 69 when flock itself is unavailable — fail closed). There is no option to skip
it. A holder note beside the host lock says who holds it (checkout, command, start time) — PIDs are not comparable
between sessions, so the note names the run instead.

It does not replace the runbook's judgement (load, memory, the other session's plans): it makes the one thing that
must never happen — two measured runs at once — impossible rather than merely discouraged.
"""
from __future__ import annotations

import atexit
import datetime as dt
import importlib.util
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOST_LOCK_DIR_ENV = "PE_HOST_LOCK_DIR"            # tests only: a directory of their own instead of the shared one
HOST_LOCK_NAME = "heavy-workload.lock"


def _bench_lock():
    path = REPO / "ops" / "backup" / "benchmarks" / "bench_lock.py"
    spec = importlib.util.spec_from_file_location("_pe_bench_lock", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def host_lock_path(env=None) -> Path:
    env = os.environ if env is None else env
    base = env.get(HOST_LOCK_DIR_ENV) or (Path.home() / ".local" / "share" / "pe-host-locks")
    return Path(base).expanduser() / HOST_LOCK_NAME


class Held:
    """Both locks, held until release() or the end of the process."""

    def __init__(self, locks: list, note: Path, record: dict):
        self.locks, self.note, self.record = locks, note, record

    def release(self) -> None:
        try:
            if self.note.exists() and json.loads(self.note.read_text()).get("token") == self.record["token"]:
                self.note.unlink()
        except (OSError, ValueError):
            pass
        for lock in reversed(self.locks):
            lock.release()
        self.locks = []


def acquire(purpose: str, *, suite_lock: bool = True, env=None) -> Held:
    """Take the host lock (and the suite lock) now, or exit: 75 when another run holds one, 69 when flock is
    unavailable or a lock path is unsafe. Never waits."""
    B = _bench_lock()
    path = host_lock_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    note = path.with_suffix(".holder.json")
    locks = []
    try:
        try:
            locks.append(B.acquire_benchmark_lock(purpose, str(path)))
        except B.LockHeld:
            try:
                holder = json.loads(note.read_text())
                who = (f"held since {holder.get('started_utc')} by {holder.get('purpose')!r} "
                       f"(checkout {holder.get('checkout')})")
            except (OSError, ValueError):
                who = "the holder left no note"
            print(f"REFUSED: another measured run holds the host lock {path} — {who}. Two measured runs never share "
                  f"this host; nothing was started. Retry when it has ended.", file=sys.stderr, flush=True)
            raise SystemExit(B.EXIT_LOCK_HELD) from None
        if suite_lock:
            try:
                locks.append(B.acquire_benchmark_lock(purpose))
            except B.LockHeld as exc:
                print(f"REFUSED: {exc}. A disk-heavy test suite or benchmark is running in this session; nothing was "
                      f"started.", file=sys.stderr, flush=True)
                raise SystemExit(B.EXIT_LOCK_HELD) from None
    except B.LockError as exc:                       # LockUnavailable / LockUnsafe: fail closed
        for lock in locks:
            lock.release()
        print(f"REFUSED: the run lock is unavailable ({exc}); a measured run never starts unlocked.", file=sys.stderr, flush=True)
        raise SystemExit(B.EXIT_LOCK_UNAVAILABLE) from None
    except SystemExit:
        for lock in locks:
            lock.release()
        raise
    record = {"purpose": purpose, "checkout": str(REPO), "command": " ".join(sys.argv),
              "started_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
              "token": os.urandom(8).hex(), "host_lock": str(path), "suite_lock": B.LOCK_PATH if suite_lock else None,
              "note": "PIDs are not comparable between sessions (separate PID namespaces): this note names the run"}
    tmp = note.with_name(note.name + ".tmp")
    tmp.write_text(json.dumps(record, indent=1) + "\n")
    os.replace(tmp, note)
    held = Held(locks, note, record)
    # The kernel drops the lock when the process ends, however it ends. The NOTE is only a file: remove it on every
    # orderly exit as well (a comparison stopped by SIGTERM returns through its cleanup and exits normally — it left
    # its note behind, 2026-12-01). After SIGKILL the note stays; status() says whether the lock itself is held.
    atexit.register(held.release)
    return held


def status(env=None) -> dict:
    """Whether the host lock is HELD right now (asked of the kernel, not of the note), and what the note says.
    A note without a held lock is stale: its run ended without removing it (killed)."""
    B = _bench_lock()
    path = host_lock_path(env)
    note = path.with_suffix(".holder.json")
    try:
        holder = json.loads(note.read_text())
    except (OSError, ValueError):
        holder = None
    if not path.exists():
        return {"held": False, "note": holder, "stale_note": holder is not None}
    try:
        probe = B.acquire_benchmark_lock("status probe", str(path))
    except B.LockHeld:
        return {"held": True, "note": holder, "stale_note": False}
    except B.LockError as exc:
        return {"held": None, "note": holder, "stale_note": False, "error": str(exc)}
    probe.release()
    return {"held": False, "note": holder, "stale_note": holder is not None}


if __name__ == "__main__":
    print(json.dumps(status(), indent=1))
