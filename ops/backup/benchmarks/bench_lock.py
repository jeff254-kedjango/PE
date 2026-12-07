"""The shared, host-wide lock that serializes disk-heavy disaster-recovery benchmarks and integration
tests (ops/README.md §3.4.9).

    LOCK_PATH = /tmp/weespas-disaster-recovery-benchmark.lock    (one path for every worktree / user)

    with hold_benchmark_lock("media W1"):      # non-blocking: raises LockHeld at once if taken
        ...disk-heavy work...

Semantics
  * exclusive, NON-BLOCKING flock(2) on an open descriptor: a second process is refused immediately
    (LockHeld) — it never waits for the first to finish;
  * released by closing the descriptor: on success, exception, handled termination, and — because
    the kernel drops flock locks when the last descriptor of the open file closes — also when the
    owning process crashes or is killed. A crashed holder never leaves the lock taken;
  * the lock file is never unlinked (unlinking would let two processes lock two different inodes of
    the same path);
  * the path is opened with O_NOFOLLOW (a symlink planted in /tmp is refused, never followed); the
    opened object must be a regular file with exactly one link, still named by the path after locking
    (same device + inode) — anything else is LockUnsafe;
  * no flock facility (no fcntl module, ENOLCK, EINVAL/EOPNOTSUPP from the filesystem): LockUnavailable.
    Callers FAIL CLOSED — a benchmark never runs unlocked.

Exit status used by the CLIs for a refusal: EXIT_LOCK_HELD (75, EX_TEMPFAIL — retry later) and
EXIT_LOCK_UNAVAILABLE (69, EX_UNAVAILABLE).
"""
from __future__ import annotations

import contextlib
import errno
import os
import stat

LOCK_PATH = "/tmp/weespas-disaster-recovery-benchmark.lock"  # nosec B108  # fixed host-wide lock name shared on purpose; acquire_benchmark_lock opens it O_RDONLY|O_CREAT|O_NOFOLLOW, never writes or truncates, and refuses non-regular / multiply linked / replaced files
EXIT_LOCK_HELD = 75
EXIT_LOCK_UNAVAILABLE = 69

try:  # fcntl is POSIX-only; without it there is no lock, and nothing disk-heavy may run
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - not on Linux
    _fcntl = None


class LockError(RuntimeError):
    """The benchmark lock could not be taken; nothing disk-heavy may start."""


class LockHeld(LockError):
    """Another process holds the shared benchmark lock."""


class LockUnavailable(LockError):
    """flock is not available here: refuse (fail closed) rather than run unlocked."""


class LockUnsafe(LockError):
    """The lock path is not a plain, singly linked regular file (symlink, directory, FIFO, …)."""


class BenchmarkLock:
    """An acquired lock. release() is idempotent; the object is also a context manager."""

    def __init__(self, fd: int, path: str, purpose: str):
        self.fd, self.path, self.purpose = fd, path, purpose

    @property
    def held(self) -> bool:
        return self.fd is not None

    def release(self) -> None:
        fd, self.fd = self.fd, None
        if fd is None:
            return
        try:
            _fcntl.flock(fd, _fcntl.LOCK_UN)
        except OSError:
            pass                      # closing the descriptor below releases it regardless
        finally:
            os.close(fd)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
        return False


def acquire_benchmark_lock(purpose: str, path: str = LOCK_PATH) -> BenchmarkLock:
    """Take the lock now or raise LockHeld / LockUnavailable / LockUnsafe. Never blocks."""
    if _fcntl is None:
        raise LockUnavailable("the fcntl module (flock) is unavailable on this platform: refusing to run "
                              "a disk-heavy benchmark without the shared lock")
    flags = os.O_RDONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) \
        | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags, 0o644)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise LockUnsafe(f"{path} is a symbolic link: refused (never followed)") from None
        raise LockUnsafe(f"cannot open the benchmark lock {path}: {exc.strerror or exc}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise LockUnsafe(f"{path} is not a regular file: refused")
        if st.st_nlink != 1:
            raise LockUnsafe(f"{path} has {st.st_nlink} links (expected 1): refused")
        try:
            _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        except BlockingIOError:
            raise LockHeld(f"another process holds the shared benchmark lock {path}: refusing to start "
                           f"{purpose} (disk-heavy runs are never concurrent; retry when it is released)") from None
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                raise LockHeld(f"another process holds the shared benchmark lock {path}") from None
            raise LockUnavailable(f"flock on {path} failed ({exc.strerror or exc}): refusing to run "
                                  f"{purpose} unlocked") from None
        # The path must still name the inode we locked (not replaced between open and flock).
        try:
            cur = os.lstat(path)
        except OSError:
            cur = None
        if cur is None or (cur.st_dev, cur.st_ino) != (st.st_dev, st.st_ino):
            raise LockUnsafe(f"{path} was replaced while it was being locked: refused")
    except BaseException:
        os.close(fd)
        raise
    return BenchmarkLock(fd, path, purpose)


@contextlib.contextmanager
def hold_benchmark_lock(purpose: str, path: str = LOCK_PATH):
    lock = acquire_benchmark_lock(purpose, path)
    try:
        yield lock
    finally:
        lock.release()
