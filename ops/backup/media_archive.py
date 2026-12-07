"""Uploaded-media archive of a backup set: creation, verification and restoration (ops/README.md,
"Uploaded media: backup and restore").

The media artifact of a backup set (`<set>.media.tar.gz.gpg`, written by pg_backup --media) is a
gzip-compressed POSIX (pax) tar, encrypted with the backup passphrase. Format
"weespas-media-archive/2" (this module) holds exactly:

    files/<relative path>      one member per directory (DIRTYPE) and per regular file (REGTYPE) of
                               the media root, in sorted pre-order; nothing else — no links, devices,
                               FIFOs, sparse or continuation members
    INVENTORY.json             LAST member: the content inventory written from the bytes actually read
                               from the source — every directory, and every file's relative path,
                               size and SHA-256 — plus the set it belongs to (set_id, service and the
                               database dump's clear-text SHA-256)

Authentication: the inventory lives INSIDE the encrypted archive, so altering it means producing a new
ciphertext, which requires the passphrase (gpg's integrity protection, MDC, fails decryption of a
modified ciphertext); the manifest additionally records the archive's clear-text SHA-256, the
inventory's own SHA-256, the file count and the byte total, and the inventory names the set and its
database dump — a genuine media artifact of ANOTHER set does not verify against this manifest.

Every member name and header field is untrusted input (check_relpath, _classify): an absolute,
traversing, backslash-separated, drive-prefixed, empty-component, control-character, over-long or
non-UTF-8 name, a duplicate, or two names that are equal after Unicode NFC normalisation or that
make a path both a file and a directory, are all refused. Ownership, permission bits, link targets
and device numbers in the archive are never applied.

Memory: data is streamed in CHUNK-sized blocks through bounded queues (no file and no archive is
ever read whole); the per-file bookkeeping (path, size, 32-byte digest) is O(number of files), not
O(bytes) — about 0.3 KiB per file.

    python -m PE.ops.backup.media_archive restore --manifest SET.manifest.json --dest /srv/recovery/uploads
    python -m PE.ops.backup.media_archive verify  --manifest SET.manifest.json
        # BACKUP_PASSPHRASE_FILE names the passphrase file (as for pg_backup / pg_restore_drill)
"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import gzip
import hashlib
import json
import os
import queue
import re
import stat
import subprocess  # nosec B404  # runs gpg with fixed argument vectors
import sys
import tarfile
import tempfile
import threading
import time
import unicodedata
import uuid
import zlib
from pathlib import Path

ARCHIVE_FORMAT = "weespas-media-archive/2"
INVENTORY_FORMAT = "weespas-media-inventory/1"
INVENTORY_NAME = "INVENTORY.json"
FILES_PREFIX = "files/"
CHUNK = 1 << 20                      # streaming block: every read / write / hash is at most this big
QUEUE_DEPTH = 8                      # bounded producer/consumer queues: ≤ QUEUE_DEPTH × CHUNK in flight
MAX_PATH_BYTES = 4096
MAX_NAME_BYTES = 255
MAX_DEPTH = 128
MAX_INVENTORY_BYTES = 256 << 20      # 256 MiB of JSON ≈ 2 million files: refuse anything larger
DEFAULT_DIR_MODE, DEFAULT_FILE_MODE = 0o750, 0o640
DEFAULT_COMPRESS_LEVEL = 0           # see ops/README.md: uploaded media is already compressed
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_DRIVE = re.compile(r"^[A-Za-z]:")
_BAD_CHAR = re.compile(r"[\x00-\x1f\x7f\\]")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


class MediaError(RuntimeError):
    """Base class: the media artifact cannot be (safely) created, verified or restored."""


class UnsafeMember(MediaError):
    """An archive member (or inventory entry) is unsafe, malformed or of an unsupported type."""


class SourceChanged(MediaError):
    """The media directory changed while it was being archived: the archive is not a snapshot."""


class UnsupportedSource(MediaError):
    """The media directory holds entries this format does not back up (links, devices, …)."""


class DestinationRefused(MediaError):
    """The recovery destination exists, is locked by another restore, or is otherwise unusable."""


class RestoreFailed(MediaError):
    """Extraction or post-extraction verification failed; `result` carries the details."""

    def __init__(self, msg: str, result: dict | None = None):
        super().__init__(msg)
        self.result = result or {}


# ---- names -------------------------------------------------------------------------------------

def check_relpath(p) -> str | None:
    """None if `p` is a safe relative POSIX path inside the media root, else the problem. Purely
    lexical and component-based (no string-prefix containment test): every component must be a
    plain name — not empty, '.', or '..' — so the path cannot climb out of whatever root it is
    joined to; extraction additionally walks it component by component with O_NOFOLLOW."""
    if not isinstance(p, str) or not p:
        return "empty path"
    try:
        b = p.encode("utf-8")
    except UnicodeEncodeError:
        return "not valid UTF-8"
    if len(b) > MAX_PATH_BYTES:
        return "path too long"
    bad = _BAD_CHAR.search(p)
    if bad:
        return "backslash (alternate path separator) in path" if bad.group() == "\\" else "control character in path"
    if p.startswith("/"):
        return "absolute path"
    if _DRIVE.match(p):
        return "drive-qualified path"
    parts = p.split("/")
    if len(parts) > MAX_DEPTH:
        return "path too deep"
    for part in parts:
        if part in ("", ".", ".."):
            return "empty, '.' or '..' path component (traversal)"
        if len(part.encode("utf-8")) > MAX_NAME_BYTES:
            return "path component too long"
    return None


class _PathSet:
    """Duplicate / conflict detection over normalised paths: exact duplicates, NFC-equivalent names
    (distinct byte strings that some filesystems and clients treat as the same name), and a path
    used both as a file and as a directory. O(number of entries)."""

    def __init__(self):
        self.files: set[str] = set()
        self.dirs: set[str] = set()
        self.ancestors: set[str] = set()

    def add(self, path: str, is_dir: bool) -> str | None:
        key = unicodedata.normalize("NFC", path)
        if key in self.files or key in self.dirs:
            return "duplicate path" if (path in self.files or path in self.dirs) else \
                "conflicting path (equal to another after Unicode normalisation)"
        if not is_dir and key in self.ancestors:
            return "conflicting path (a file where another entry needs a directory)"
        parts = key.split("/")
        for i in range(1, len(parts)):
            anc = "/".join(parts[:i])
            if anc in self.files:
                return "conflicting path (a directory where another entry is a file)"
            self.ancestors.add(anc)
        (self.dirs if is_dir else self.files).add(key)
        return None


# ---- small process / stream helpers ------------------------------------------------------------

def _kill_group(proc) -> None:
    import signal
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        try:
            proc.kill()
        except OSError:
            pass


class _Deadline:
    """Kill a child process group that outlives `timeout` seconds."""

    def __init__(self, proc, timeout: float):
        self.fired = False
        self._t = threading.Timer(timeout, self._fire, args=(proc,))
        self._t.daemon = True
        self._t.start()

    def _fire(self, proc):
        self.fired = True
        _kill_group(proc)

    def cancel(self):
        self._t.cancel()


_F_SETPIPE_SZ = 1031          # Linux fcntl: pipe capacity


def _widen_pipe(f) -> None:
    """Best effort: a 1 MiB pipe between Python and gpg instead of the 64 KiB default (measured:
    with 64 KiB the two sides stall each other at every few blocks — 55 vs 76-94 MiB/s verifying)."""
    if f is None:
        return
    try:
        fcntl.fcntl(f.fileno(), _F_SETPIPE_SZ, CHUNK)
    except OSError:
        pass                  # not Linux, or above /proc/sys/fs/pipe-max-size: the default still works


def _write_all(fd: int, data) -> None:
    """os.write until every byte is written (a short write is retried; ENOSPC etc. raise)."""
    mv = memoryview(data)
    while mv:
        n = os.write(fd, mv)
        mv = mv[n:]


def _read_exact(fd: int, n: int) -> bytes:
    """Up to n bytes from fd (fewer only at end of file)."""
    out = []
    while n > 0:
        b = os.read(fd, min(n, CHUNK))
        if not b:
            break
        out.append(b)
        n -= len(b)
    return b"".join(out) if len(out) != 1 else out[0]


_EOF = None


def _qput(q: queue.Queue, item, stop: threading.Event) -> bool:
    while not stop.is_set():
        try:
            q.put(item, timeout=0.2)
            return True
        except queue.Full:
            continue
    return False


def _qget(q: queue.Queue, stop: threading.Event):
    while True:
        try:
            return q.get(timeout=0.2)
        except queue.Empty:
            if stop.is_set():
                return _EOF


class _Prefetch:
    """The reading pipeline, three threads joined by bounded queues (≤ QUEUE_DEPTH blocks each):

        read     raw_read(CHUNK) — os.read of the retained archive, or the decryptor
        hash     SHA-256 + byte count of the RAW (gzip) stream — what the manifest's sha256_plain
                 records; optionally tees the raw bytes to `tee_fd` (the retained artifact)
        inflate  gzip decoding with max_length=CHUNK (a decompression bomb cannot grow memory); the
                 gzip trailer (CRC-32, ISIZE) is checked by zlib; data after the gzip member, or a
                 stream that ends before it, is an error

    read() returns the inflated tar stream, at most one block at a time. Any thread's failure is
    surfaced to the consumer (OSError from read()); close() stops all three."""

    def __init__(self, raw_read, *, tee_fd: int | None = None):
        self.h = hashlib.sha256()
        self.n = 0
        self.err: BaseException | None = None
        self._stop = threading.Event()
        self._q1: queue.Queue = queue.Queue(QUEUE_DEPTH)
        self._q2: queue.Queue = queue.Queue(QUEUE_DEPTH)
        self._q3: queue.Queue = queue.Queue(QUEUE_DEPTH)
        self._raw, self._tee = raw_read, tee_fd
        self._buf = b""
        self._eof = False
        self._threads = [threading.Thread(target=self._guard, args=(fn,), daemon=True)
                         for fn in (self._read_loop, self._hash_loop, self._inflate_loop)]
        for t in self._threads:
            t.start()

    def _guard(self, fn):
        try:
            fn()
        except BaseException as exc:  # surfaced to the consumer
            if self.err is None:
                self.err = exc
            self._stop.set()

    def _read_loop(self):
        while not self._stop.is_set():
            b = self._raw(CHUNK)
            if not b:
                break
            if not _qput(self._q1, b, self._stop):
                return
        _qput(self._q1, _EOF, self._stop)

    def _hash_loop(self):
        while True:
            b = _qget(self._q1, self._stop)
            if b is _EOF:
                break
            self.h.update(b)
            self.n += len(b)
            if self._tee is not None:
                _write_all(self._tee, b)
            if not _qput(self._q2, b, self._stop):
                return
        if not self._stop.is_set():
            _qput(self._q2, _EOF, self._stop)

    def _inflate_loop(self):
        d = zlib.decompressobj(31)
        while True:
            b = _qget(self._q2, self._stop)
            if b is _EOF:
                break
            if d.eof:
                if b:
                    raise zlib.error("data after the end of the gzip stream")
                continue
            data = b
            while data:
                out = d.decompress(data, CHUNK)
                if out and not _qput(self._q3, out, self._stop):
                    return
                if d.eof:
                    if d.unused_data or d.unconsumed_tail:
                        raise zlib.error("data after the end of the gzip stream")
                    break
                data = d.unconsumed_tail
        if self._stop.is_set():
            return
        if not d.eof:
            raise EOFError("the gzip stream ended before its trailer (truncated archive)")
        _qput(self._q3, _EOF, self._stop)

    def read(self, size: int = -1) -> bytes:
        if not self._buf and not self._eof:
            item = _qget(self._q3, self._stop)
            if item is _EOF:
                self._eof = True
                for t in self._threads:
                    t.join(timeout=30)
                if self.err is not None:
                    self._raise_err()
            else:
                self._buf = item
        if size is None or size < 0 or size >= len(self._buf):
            out, self._buf = self._buf, b""
        else:
            out, self._buf = self._buf[:size], self._buf[size:]
        return out

    def _raise_err(self):
        e = self.err
        if isinstance(e, MediaError):
            raise e
        if isinstance(e, (zlib.error, EOFError)):
            raise UnsafeMember(f"the media archive is not a readable gzip stream ({type(e).__name__}: {e})")
        raise MediaError(f"reading the media archive failed: {type(e).__name__}: {e}")

    def drain(self) -> None:
        while self.read(CHUNK):
            pass

    def close(self) -> None:
        if not self._eof or self.err is not None:
            self._stop.set()
        for q in (self._q1, self._q2, self._q3):
            try:
                while True:
                    q.get_nowait()
            except queue.Empty:
                pass
        for t in self._threads:
            t.join(timeout=30)


class _FileHasher:
    """Per-file SHA-256 in its own thread: feed(chunk) in order, end(rel) after a file's last chunk;
    results[rel] = (size, digest bytes). Bounded queue."""

    def __init__(self):
        self.results: dict[str, tuple[int, bytes]] = {}
        self.err: BaseException | None = None
        self._stop = threading.Event()
        self._q: queue.Queue = queue.Queue(QUEUE_DEPTH * 4)
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self):
        h, n = hashlib.sha256(), 0
        try:
            while True:
                item = _qget(self._q, self._stop)
                if item is _EOF:
                    return
                rel, b = item
                if b is None:
                    self.results[rel] = (n, h.digest())
                    h, n = hashlib.sha256(), 0
                else:
                    h.update(b)
                    n += len(b)
        except BaseException as exc:
            self.err = exc
            self._stop.set()

    def feed(self, b) -> None:
        if not _qput(self._q, ("", b), self._stop) and self.err:
            raise MediaError(f"hashing failed: {self.err}")

    def end(self, rel: str) -> None:
        if not _qput(self._q, (rel, None), self._stop) and self.err:
            raise MediaError(f"hashing failed: {self.err}")

    def finish(self) -> dict:
        _qput(self._q, _EOF, self._stop)
        self._t.join()
        if self.err is not None:
            raise MediaError(f"hashing failed: {type(self.err).__name__}: {self.err}")
        return self.results

    def abort(self) -> None:
        self._stop.set()
        self._t.join(timeout=30)


class _HashingWriter:
    """Writer side of the backup pipeline: write() queues a block; a thread hashes it (SHA-256 of the
    clear-text archive) and writes it to `sink_write` (gpg's stdin). Bounded queue."""

    def __init__(self, sink_write):
        self.h = hashlib.sha256()
        self.n = 0
        self.err: BaseException | None = None
        self._q: queue.Queue = queue.Queue(QUEUE_DEPTH * 4)
        self._sink = sink_write
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self):
        try:
            while True:
                b = self._q.get()
                if b is None:
                    return
                self.h.update(b)
                self.n += len(b)
                self._sink(b)
        except BaseException as exc:
            self.err = exc
            while self._q.get() is not None:      # keep the producer unblocked until it stops
                pass

    def write(self, b) -> int:
        if self.err is not None:
            raise OSError(f"writing the media archive failed: {type(self.err).__name__}: {self.err}")
        if b:
            self._q.put(bytes(b))
        return len(b)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self._q.put(None)
        self._t.join()
        if self.err is not None:
            raise OSError(f"writing the media archive failed: {type(self.err).__name__}: {self.err}")


# ---- source walk with change detection ----------------------------------------------------------

def _sig(st) -> tuple:
    return (st.st_dev, st.st_ino, stat.S_IFMT(st.st_mode), st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _open_dir(name, dir_fd: int | None = None) -> int:
    return os.open(name, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=dir_fd)


def _walk(root_fd: int, unsupported: list, rel: str = "", depth: int = 0):
    """Sorted pre-order walk of the tree under root_fd WITHOUT following any symlink. Yields
    ("dir", rel, lstat) and ("file", rel, lstat, dir_fd, name); anything else (symlink, FIFO,
    socket, device, an unsafe or non-UTF-8 name) is appended to `unsupported`."""
    if depth > MAX_DEPTH:
        unsupported.append((rel, "directory nesting deeper than %d" % MAX_DEPTH))
        return
    with os.scandir(root_fd) as it:
        entries = sorted(it, key=lambda e: e.name)
    for e in entries:
        child = f"{rel}/{e.name}" if rel else e.name
        problem = check_relpath(child)
        if problem:
            unsupported.append((child.encode("utf-8", "surrogateescape").decode("utf-8", "replace"), problem))
            continue
        try:
            st = e.stat(follow_symlinks=False)
        except FileNotFoundError:
            raise SourceChanged(f"{child}: removed while being archived") from None
        if stat.S_ISREG(st.st_mode):
            yield ("file", child, st, root_fd, e.name)
        elif stat.S_ISDIR(st.st_mode):
            yield ("dir", child, st)
            fd = _open_dir(e.name, dir_fd=root_fd)
            try:
                if _sig(os.fstat(fd))[:3] != _sig(st)[:3]:
                    raise SourceChanged(f"{child}: directory replaced while being archived")
                yield from _walk(fd, unsupported, child, depth + 1)
            finally:
                os.close(fd)
        else:
            kind = ("symbolic link" if stat.S_ISLNK(st.st_mode) else "FIFO" if stat.S_ISFIFO(st.st_mode)
                    else "socket" if stat.S_ISSOCK(st.st_mode) else "device or special file")
            unsupported.append((child, kind))


def _snapshot_signatures(root: Path) -> tuple[dict, list]:
    """{rel: signature} of every directory and regular file under root (stat only, no reads)."""
    sigs, unsupported = {}, []
    fd = _open_dir(str(root))
    try:
        sigs[""] = _sig(os.fstat(fd))
        for item in _walk(fd, unsupported):
            sigs[item[1]] = _sig(item[2])
    finally:
        os.close(fd)
    return sigs, unsupported


class _SourceFile:
    """File-like view of exactly `size` bytes of an open source file, hashing what it returns; a
    short read means the file shrank while being archived."""

    def __init__(self, fd: int, size: int, rel: str):
        self.fd, self.left, self.rel = fd, size, rel
        self.h = hashlib.sha256()

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            n = self.left
        n = min(n, self.left)
        if n == 0:
            return b""
        b = _read_exact(self.fd, n)
        if len(b) != n:
            raise SourceChanged(f"{self.rel}: file truncated while being archived")
        self.left -= n
        self.h.update(b)
        return b


RACY_WINDOW_NS = 2_000_000_000


def _rehash(root_fd: int, rel: str) -> str:
    """SHA-256 of `rel` under root_fd, opened component by component without following symlinks."""
    parts = rel.split("/")
    fd, opened = root_fd, []
    try:
        for part in parts[:-1]:
            fd = _open_dir(part, dir_fd=fd)
            opened.append(fd)
        f = os.open(parts[-1], os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=fd)
    except OSError:
        raise SourceChanged(f"{rel}: removed or replaced while being archived") from None
    finally:
        for o in opened:
            os.close(o)
    try:
        h = hashlib.sha256()
        while True:
            b = os.read(f, CHUNK)
            if not b:
                return h.hexdigest()
            h.update(b)
    finally:
        os.close(f)


def create_archive(src: Path, out, *, binding: dict, compress_level: int = DEFAULT_COMPRESS_LEVEL,
                   on_file=None) -> dict:
    """Write the media archive of `src` (format ARCHIVE_FORMAT) to the binary stream `out`.

    The whole tree is first stat-ed (no reads). Each file is then opened relative to its directory
    with O_NOFOLLOW, checked (fstat) to be the same regular file the walk saw, read exactly once —
    the bytes hashed are the bytes archived — and checked again after reading (no growth, no
    truncation, same size / mtime / ctime). After the last file the whole tree is stat-ed again. The
    three views — at the start, as read, at the end — must be identical: any file or directory
    added, removed, replaced or modified at any time during the run raises SourceChanged (ctime
    cannot be set from user space, so an in-place rewrite is always visible). Links and special files
    raise UnsupportedSource. Returns the summary recorded in the manifest plus the
    in-memory inventory {rel: (size, sha256 hex)} (for the backup's reference check)."""
    if not 0 <= compress_level <= 9:
        raise ValueError("compress_level must be 0..9")
    t0 = time.monotonic()
    t_start_ns = time.time_ns()
    before, unsupported_before = _snapshot_signatures(src)
    if unsupported_before:
        sample = "; ".join(f"{p} ({why})" for p, why in unsupported_before[:5])
        raise UnsupportedSource(f"{len(unsupported_before)} unsupported entr"
                                f"{'y' if len(unsupported_before) == 1 else 'ies'} in the media directory (only "
                                f"directories and regular files are backed up): {sample}")
    root_fd = _open_dir(str(src))
    files: dict[str, tuple[int, str]] = {}
    dirs: list[str] = []
    seen: dict[str, tuple] = {}
    unsupported: list = []
    total = 0
    try:
        seen[""] = _sig(os.fstat(root_fd))
        gz = gzip.GzipFile(fileobj=out, mode="wb", compresslevel=compress_level, mtime=0)
        tf = tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT, encoding="utf-8",
                          copybufsize=CHUNK)
        for item in _walk(root_fd, unsupported):
            kind, rel, lst = item[0], item[1], item[2]
            seen[rel] = _sig(lst)
            if kind == "dir":
                ti = tarfile.TarInfo(FILES_PREFIX + rel)
                ti.type, ti.mode, ti.mtime = tarfile.DIRTYPE, 0o755, int(lst.st_mtime)
                tf.addfile(ti)
                dirs.append(rel)
                continue
            dir_fd, name = item[3], item[4]
            try:
                fd = os.open(name, os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC | getattr(os, "O_NONBLOCK", 0),
                             dir_fd=dir_fd)
            except (FileNotFoundError, OSError) as exc:
                if isinstance(exc, FileNotFoundError) or exc.errno in (errno.ELOOP, errno.ENOENT):
                    raise SourceChanged(f"{rel}: removed or replaced while being archived") from None
                raise
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or _sig(st) != _sig(lst):
                    raise SourceChanged(f"{rel}: replaced or modified between listing and reading")
                ti = tarfile.TarInfo(FILES_PREFIX + rel)
                ti.type, ti.size, ti.mode, ti.mtime = tarfile.REGTYPE, st.st_size, 0o644, int(st.st_mtime)
                reader = _SourceFile(fd, st.st_size, rel)
                tf.addfile(ti, reader)
                if os.read(fd, 1):
                    raise SourceChanged(f"{rel}: file grew while being archived")
                if _sig(os.fstat(fd)) != _sig(st):
                    raise SourceChanged(f"{rel}: file modified while being archived")
            finally:
                os.close(fd)
            files[rel] = (st.st_size, reader.h.hexdigest())
            total += st.st_size
            if on_file is not None:
                on_file(rel)
        if unsupported:
            sample = "; ".join(f"{p} ({why})" for p, why in unsupported[:5])
            raise UnsupportedSource(f"{len(unsupported)} unsupported entr{'y' if len(unsupported) == 1 else 'ies'} "
                                    f"in the media directory (only directories and regular files are backed "
                                    f"up): {sample}")
        # Source-change check over the WHOLE tree: nothing added, removed or changed since it was read.
        after, unsupported_after = _snapshot_signatures(src)
        if after != seen or before != seen or unsupported_after:
            added = sorted((set(after) | set(seen)) - set(before)) + sorted(set(after) - set(seen))
            removed = sorted(set(before) - set(after)) + sorted(set(seen) - set(after))
            changed = sorted(k for k in set(after) & set(seen) & set(before)
                             if not after[k] == seen[k] == before[k])
            raise SourceChanged(f"the media directory changed while it was archived: {len(added)} added, "
                                f"{len(removed)} removed, {len(changed) + len(unsupported_after)} modified "
                                f"(e.g. {(added + removed + changed)[:3]}); quiesce uploads and retry")
        # "Racily clean" files: a same-size rewrite within one timestamp tick of the file's previous
        # write leaves size, mtime and ctime unchanged (ext4 timestamps advance per clock tick, not per
        # write). Every file touched within RACY_WINDOW_NS of the start is therefore re-read from disk
        # and its SHA-256 compared with what was archived.
        racy = [rel for rel, (sz, _h) in files.items()
                if max(seen[rel][4], seen[rel][5]) >= t_start_ns - RACY_WINDOW_NS]
        for rel in racy:
            if _rehash(root_fd, rel) != files[rel][1]:
                raise SourceChanged(f"{rel}: rewritten in place while being archived (detected by re-reading)")
        inv = {"format": INVENTORY_FORMAT, **binding, "file_count": len(files), "dir_count": len(dirs),
               "total_bytes": total, "dirs": dirs,
               "files": [[p, s, h] for p, (s, h) in files.items()]}
        raw = json.dumps(inv, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ti = tarfile.TarInfo(INVENTORY_NAME)
        ti.type, ti.size, ti.mode, ti.mtime = tarfile.REGTYPE, len(raw), 0o644, 0
        import io
        tf.addfile(ti, io.BytesIO(raw))
        tf.close()
        gz.close()
    finally:
        os.close(root_fd)
    return {"summary": {"format": ARCHIVE_FORMAT, "files": len(files), "dirs": len(dirs), "content_bytes": total,
                        "inventory_sha256": hashlib.sha256(raw).hexdigest(), "inventory_bytes": len(raw),
                        "compress_level": compress_level, "source_change_check": "passed",
                        "recently_modified_files_rehashed": len(racy),
                        "archive_seconds": round(time.monotonic() - t0, 3)},
            "inventory": files}


def write_encrypted_archive(src: Path, dst: Path, gpg_cmd: list[str], *, binding: dict,
                            compress_level: int = DEFAULT_COMPRESS_LEVEL, timeout: float = 7200,
                            on_file=None) -> dict:
    """create_archive → SHA-256 of the clear-text stream → gpg (stdin → `dst`), in one streamed pass:
    no clear-text archive is ever written to disk. `gpg_cmd` must read stdin and write --output dst."""
    errf = tempfile.TemporaryFile()
    proc = subprocess.Popen(gpg_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errf,  # nosec B603  # argv list built by the caller (pg_backup: "gpg" + MEDIA_GPG_ARGS + passphrase file + output path); no shell
                            start_new_session=True)
    dog = _Deadline(proc, timeout)
    _widen_pipe(proc.stdin)
    stdin_fd = proc.stdin.fileno()
    sink = _HashingWriter(lambda b: _write_all(stdin_fd, b))
    try:
        try:
            res = create_archive(src, sink, binding=binding, compress_level=compress_level, on_file=on_file)
        finally:
            try:
                sink.close()
            finally:
                proc.stdin.close()
        rc = proc.wait()
    except BaseException:
        _kill_group(proc)
        proc.wait()
        raise
    finally:
        dog.cancel()
    if dog.fired:
        raise MediaError(f"encrypting the media archive timed out after {timeout:.0f}s")
    if rc != 0:
        errf.seek(0)
        raise MediaError(f"gpg failed to encrypt the media archive (exit {rc}): "
                         f"{errf.read().decode(errors='replace').strip()[-300:]}")
    errf.close()
    res["summary"].update({"sha256_plain": sink.h.hexdigest(), "bytes_plain": sink.n})
    return res


# ---- reading an archive --------------------------------------------------------------------------

_FILE_TYPES = (tarfile.REGTYPE, tarfile.AREGTYPE)


def _classify(m: tarfile.TarInfo) -> tuple[str, str]:
    """("file" | "dir" | "inventory", relative path) or raise UnsafeMember."""
    name = m.name
    shown = repr(name[:120])
    if getattr(m, "sparse", None) is not None or any(k.startswith("GNU.sparse") for k in m.pax_headers):
        raise UnsafeMember(f"sparse member {shown} is not supported")
    if m.type in (tarfile.SYMTYPE, tarfile.LNKTYPE):
        raise UnsafeMember(f"link member {shown} (symbolic and hard links are refused)")
    if m.type in (tarfile.CHRTYPE, tarfile.BLKTYPE, tarfile.FIFOTYPE):
        raise UnsafeMember(f"special-file member {shown} (devices and FIFOs are refused)")
    if m.type not in _FILE_TYPES and m.type != tarfile.DIRTYPE:
        raise UnsafeMember(f"member {shown} has unsupported type {m.type!r}")
    if name == INVENTORY_NAME and m.type in _FILE_TYPES:
        return "inventory", ""
    if not isinstance(name, str) or not name.startswith(FILES_PREFIX):
        raise UnsafeMember(f"unexpected member {shown} (outside {FILES_PREFIX})")
    rel = name[len(FILES_PREFIX):]
    problem = check_relpath(rel)
    if problem:
        raise UnsafeMember(f"unsafe member name {shown}: {problem}")
    if m.type == tarfile.DIRTYPE:
        if m.size:
            raise UnsafeMember(f"directory member {shown} has a size")
        return "dir", rel
    if m.size < 0:
        raise UnsafeMember(f"member {shown} has a negative size")
    return "file", rel


def parse_inventory(raw: bytes, *, binding: dict | None = None) -> dict:
    """Validate the inventory member; returns {"files": {rel: (size, digest bytes)}, "dirs": set,
    "file_count", "dir_count", "total_bytes", "sha256"}. Raises UnsafeMember."""
    try:
        inv = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UnsafeMember(f"the media inventory is not valid JSON ({type(exc).__name__})") from None
    if not isinstance(inv, dict) or inv.get("format") != INVENTORY_FORMAT:
        raise UnsafeMember("the media inventory has an unknown format")
    for k in ("files", "dirs"):
        if not isinstance(inv.get(k), list):
            raise UnsafeMember(f"the media inventory has no {k} list")
    for k in ("file_count", "dir_count", "total_bytes"):
        v = inv.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise UnsafeMember(f"the media inventory's {k} is not a non-negative integer")
    paths = _PathSet()
    dirs: set[str] = set()
    for d in inv["dirs"]:
        problem = check_relpath(d) or paths.add(d, True)
        if problem:
            raise UnsafeMember(f"inventory directory {str(d)[:120]!r}: {problem}")
        dirs.add(d)
    files: dict[str, tuple[int, bytes]] = {}
    total = 0
    for e in inv["files"]:
        if (not isinstance(e, list) or len(e) != 3 or not isinstance(e[1], int) or isinstance(e[1], bool)
                or e[1] < 0 or not isinstance(e[2], str) or not _SHA256_HEX.match(e[2])):
            raise UnsafeMember(f"malformed inventory entry {str(e)[:160]}")
        problem = check_relpath(e[0]) or paths.add(e[0], False)
        if problem:
            raise UnsafeMember(f"inventory entry {str(e[0])[:120]!r}: {problem}")
        files[e[0]] = (e[1], bytes.fromhex(e[2]))
        total += e[1]
    for a in paths.ancestors:
        if a not in dirs:
            raise UnsafeMember(f"inventory lists entries under {a[:120]!r} but not the directory itself")
    if inv["file_count"] != len(files) or inv["dir_count"] != len(dirs) or inv["total_bytes"] != total:
        raise UnsafeMember("the media inventory's counts do not match its entries")
    for k, v in (binding or {}).items():
        if inv.get(k) != v:
            raise UnsafeMember(f"the media inventory belongs to another backup set ({k} differs)")
    return {"files": files, "dirs": dirs, "file_count": len(files), "dir_count": len(dirs),
            "total_bytes": total, "sha256": hashlib.sha256(raw).hexdigest()}


def _scan(fileobj, on_dir, on_file):
    """Iterate a media archive stream, validating every member; calls on_dir(rel) and
    on_file(rel, member, reader) (reader.read(n) streams the member's data). Returns the raw
    inventory bytes. Raises UnsafeMember / MediaError."""
    paths = _PathSet()
    inventory = None
    try:
        tf = tarfile.open(fileobj=fileobj, mode="r|", bufsize=CHUNK, errorlevel=2)   # inflated by _Prefetch
        for m in tf:
            tf.members = []                                  # bounded memory: keep no TarInfo list
            if inventory is not None:
                raise UnsafeMember("members after the inventory")
            kind, rel = _classify(m)
            if kind == "inventory":
                if m.size > MAX_INVENTORY_BYTES:
                    raise UnsafeMember("the media inventory is implausibly large")
                f = tf.extractfile(m)
                inventory = f.read(m.size) if m.size else b""
                if len(inventory) != m.size:
                    raise UnsafeMember("the media inventory is truncated")
                continue
            problem = paths.add(rel, kind == "dir")
            if problem:
                raise UnsafeMember(f"member {rel[:120]!r}: {problem}")
            if kind == "dir":
                on_dir(rel)
            else:
                on_file(rel, m, tf.extractfile(m))
        tf.close()
    except (tarfile.TarError, EOFError, zlib.error, ValueError) as exc:
        raise UnsafeMember(f"the media archive is not a readable gzip tar ({type(exc).__name__}: "
                           f"{str(exc)[:200]})") from None
    except OSError as exc:
        raise MediaError(f"processing the media archive failed ({type(exc).__name__}: {str(exc)[:200]})") from None
    if inventory is None:
        raise UnsafeMember("the media archive has no inventory (truncated, or not format 2)")
    return inventory


def _compare(observed: dict, observed_dirs: set, inv: dict) -> dict:
    """Counts of missing / unexpected / mismatched files between what was seen and the inventory."""
    want = inv["files"]
    missing = [p for p in want if p not in observed]
    unexpected = [p for p in observed if p not in want]
    mismatched = [p for p, v in observed.items() if p in want and v != want[p]]
    dirs_missing = sorted(inv["dirs"] - observed_dirs)
    dirs_unexpected = sorted(observed_dirs - inv["dirs"])
    return {"missing": len(missing), "unexpected": len(unexpected), "mismatched": len(mismatched),
            "dirs_missing": len(dirs_missing), "dirs_unexpected": len(dirs_unexpected),
            "sha256_verified": sum(1 for p, v in observed.items() if p in want and v == want[p]),
            "examples": (missing[:3] + unexpected[:3] + mismatched[:3] + dirs_missing[:3] + dirs_unexpected[:3])}


def _expect_manifest(meta: dict, *, archive_sha: str, archive_bytes: int, inv: dict) -> list[str]:
    errs = []
    if archive_sha != meta.get("sha256_plain"):
        errs.append("decrypted SHA-256 does not match the manifest")
    if meta.get("bytes_plain") is not None and archive_bytes != meta["bytes_plain"]:
        errs.append(f"the clear-text archive is {archive_bytes} bytes, the manifest records {meta['bytes_plain']}")
    if inv["sha256"] != meta.get("inventory_sha256"):
        errs.append("the media inventory's SHA-256 does not match the manifest")
    if inv["file_count"] != meta.get("files") or inv["total_bytes"] != meta.get("content_bytes"):
        errs.append(f"the media inventory lists {inv['file_count']} file(s) / {inv['total_bytes']} bytes, the "
                    f"manifest records {meta.get('files')} / {meta.get('content_bytes')}")
    if meta.get("dirs") is not None and inv["dir_count"] != meta["dirs"]:
        errs.append("the media inventory's directory count does not match the manifest")
    return errs


def verify_stream(raw_read, meta: dict, *, binding: dict, tee_fd: int | None = None) -> dict:
    """Complete verification of a clear-text media archive stream against its manifest entry:
    every member validated and hashed, the inventory parsed, bound to the set, and compared with the
    members file by file; the stream's SHA-256 and size compared with the manifest. Raises MediaError
    on any problem; returns the result summary."""
    pf = _Prefetch(raw_read, tee_fd=tee_fd)
    hasher = _FileHasher()
    observed_dirs: set[str] = set()

    def on_file(rel, m, f):
        n = 0
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            hasher.feed(b)
            n += len(b)
        if n != m.size:
            raise UnsafeMember(f"member {rel[:120]!r} is truncated")
        hasher.end(rel)

    try:
        try:
            raw_inv = _scan(pf, observed_dirs.add, on_file)
            pf.drain()
        finally:
            pf.close()
        observed = hasher.finish()
    except BaseException:
        hasher.abort()
        raise
    if pf.err is not None:
        raise MediaError(f"reading the media archive failed: {type(pf.err).__name__}: {pf.err}")
    inv = parse_inventory(raw_inv, binding=binding)
    errs = _expect_manifest(meta, archive_sha=pf.h.hexdigest(), archive_bytes=pf.n, inv=inv)
    cmp_ = _compare(observed, observed_dirs, inv)
    if cmp_["missing"] or cmp_["unexpected"] or cmp_["mismatched"] or cmp_["dirs_missing"] or cmp_["dirs_unexpected"]:
        errs.append(f"the archive's members do not match its inventory: {cmp_['missing']} missing, "
                    f"{cmp_['unexpected']} unexpected, {cmp_['mismatched']} with a wrong size or SHA-256, "
                    f"{cmp_['dirs_missing'] + cmp_['dirs_unexpected']} directory difference(s) "
                    f"(e.g. {[e[:80] for e in cmp_['examples'][:3]]})")
    if errs:
        raise MediaError("; ".join(errs))
    return {"state": "verified", "files": inv["file_count"], "dirs": inv["dir_count"],
            "content_bytes": inv["total_bytes"], "sha256_verified": cmp_["sha256_verified"],
            "archive_bytes": pf.n, "inventory_sha256": inv["sha256"]}


def verify_encrypted(enc: Path, meta: dict, gpg_decrypt_cmd: list[str], *, binding: dict,
                     keep_as: Path | None = None, work_root: Path | None = None,
                     timeout: float = 3600) -> dict:
    """Decrypt `enc` (gpg_decrypt_cmd writes the clear text to stdout) and verify_stream it. With
    keep_as, the decrypted archive is teed — while it is being verified — into a 0600 file in a fresh
    0700 directory and, only after COMPLETE verification, moved to keep_as (the restore then reads
    exactly the bytes that were verified, without decrypting again). On any failure, timeout or
    exception the clear text is removed."""
    tmpdir = tmpfile = None
    tee_fd = None
    if keep_as is not None:
        tmpdir = Path(tempfile.mkdtemp(prefix="pe-media-verify-", dir=str(work_root) if work_root else None))
        os.chmod(tmpdir, 0o700)
        tmpfile = tmpdir / "media.tar.gz"
        tee_fd = os.open(tmpfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_CLOEXEC, 0o600)
    errf = tempfile.TemporaryFile()
    proc = subprocess.Popen(gpg_decrypt_cmd, stdout=subprocess.PIPE, stderr=errf,  # nosec B603  # argv list from pg_backup._gpg_decrypt_cmd (literal gpg options + two paths); no shell
                            start_new_session=True)
    dog = _Deadline(proc, timeout)
    _widen_pipe(proc.stdout)
    try:
        failure, killed = None, False
        try:
            res = verify_stream(proc.stdout.read, meta, binding=binding, tee_fd=tee_fd)
        except MediaError as exc:
            failure = exc
        finally:
            if proc.poll() is None and failure is not None:
                killed = True                    # we stopped reading: gpg's exit status says nothing
                _kill_group(proc)
            rc = proc.wait()
        if dog.fired:
            raise MediaError(f"decrypting the media archive timed out after {timeout:.0f}s")
        if rc != 0 and not killed:
            errf.seek(0)
            raise MediaError("gpg failed to decrypt the media archive (wrong passphrase or damaged file): "
                             f"{errf.read().decode(errors='replace').strip()[-300:]}")
        if failure is not None:
            raise failure
        if tee_fd is not None:
            os.fsync(tee_fd)
            os.close(tee_fd)
            tee_fd = None
            os.replace(tmpfile, keep_as)
            res["retained_as"] = str(keep_as)
        return res
    finally:
        dog.cancel()
        if proc.poll() is None:
            _kill_group(proc)
            proc.wait()
        errf.close()
        if tee_fd is not None:
            os.close(tee_fd)
        if tmpfile is not None:
            tmpfile.unlink(missing_ok=True)
        if tmpdir is not None:
            try:
                tmpdir.rmdir()
            except OSError:
                import shutil
                shutil.rmtree(tmpdir, ignore_errors=True)


# ---- restoring -----------------------------------------------------------------------------------

_RENAME_NOREPLACE = 1
_SYS_RENAMEAT2 = {"x86_64": 316, "aarch64": 276}


def _renameat2_noreplace(src_dir_fd: int, src: str, dst_dir_fd: int, dst: str) -> None:
    """rename(2) that FAILS (EEXIST) if the destination exists — also an empty directory, which plain
    rename() would silently replace. Raises DestinationRefused if the platform cannot do it."""
    libc = ctypes.CDLL(None, use_errno=True)
    fn = getattr(libc, "renameat2", None)
    a, b = os.fsencode(src), os.fsencode(dst)
    if fn is not None:
        rc = fn(ctypes.c_int(src_dir_fd), ctypes.c_char_p(a), ctypes.c_int(dst_dir_fd), ctypes.c_char_p(b),
                ctypes.c_uint(_RENAME_NOREPLACE))
    else:
        nr = _SYS_RENAMEAT2.get(os.uname().machine)
        if nr is None:
            raise DestinationRefused("atomic no-replace publication (renameat2) is not available on this "
                                     "platform: refusing to publish")
        rc = libc.syscall(ctypes.c_long(nr), ctypes.c_int(src_dir_fd), ctypes.c_char_p(a),
                          ctypes.c_int(dst_dir_fd), ctypes.c_char_p(b), ctypes.c_uint(_RENAME_NOREPLACE))
    if rc != 0:
        e = ctypes.get_errno()
        if e == errno.EEXIST or e == errno.ENOTEMPTY:
            raise DestinationRefused("the recovery destination appeared during the restore: not replaced")
        if e in (errno.EINVAL, errno.ENOSYS):
            raise DestinationRefused("this filesystem cannot rename without replacing (RENAME_NOREPLACE): "
                                     "refusing to publish")
        raise OSError(e, os.strerror(e))


def _syncfs(fd: int) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    fn = getattr(libc, "syncfs", None)
    if fn is None or fn(ctypes.c_int(fd)) != 0:
        os.sync()


def remove_tree_at(parent_fd: int, name: str, identity: tuple[int, int]) -> None:
    """Remove the directory `name` under parent_fd — only if it is still the directory this run
    created (same st_dev / st_ino, not a symlink) — without following any symlink inside it."""
    st = os.lstat(name, dir_fd=parent_fd)
    if not stat.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) != identity:
        raise MediaError(f"refusing to remove {name!r}: it is not the directory this restore created")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise MediaError(f"refusing to remove {name!r}: not owned by this user")

    def rm(dfd: int):
        with os.scandir(dfd) as it:
            entries = [(e.name, e.is_dir(follow_symlinks=False)) for e in it]
        for n, is_dir in entries:
            if is_dir:
                sub = _open_dir(n, dir_fd=dfd)
                try:
                    rm(sub)
                finally:
                    os.close(sub)
                os.rmdir(n, dir_fd=dfd)
            else:
                os.unlink(n, dir_fd=dfd)

    fd = _open_dir(name, dir_fd=parent_fd)
    try:
        if (os.fstat(fd).st_dev, os.fstat(fd).st_ino) != identity:
            raise MediaError(f"refusing to remove {name!r}: replaced while being removed")
        rm(fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent_fd)


class _DirCache:
    """Directory fds under a root fd, opened (and, with create=True, created) one component at a
    time with O_NOFOLLOW — a symlink planted anywhere on the path makes the open fail (ELOOP /
    ENOTDIR) instead of redirecting the write. Bounded number of cached fds."""

    def __init__(self, root_fd: int, *, create: bool, dir_mode: int = 0o700, limit: int = 64):
        self.root, self.create, self.dir_mode, self.limit = root_fd, create, dir_mode, limit
        self.fds: dict[str, int] = {}

    def get(self, rel_dir: str) -> int:
        if not rel_dir:
            return self.root
        fd = self.fds.get(rel_dir)
        if fd is not None:
            return fd
        parent, _, name = rel_dir.rpartition("/")
        pfd = self.get(parent)
        if self.create:
            try:
                os.mkdir(name, 0o700, dir_fd=pfd)
            except FileExistsError:
                pass                                  # opened below with O_NOFOLLOW: must be a real dir
        fd = _open_dir(name, dir_fd=pfd)
        if self.create:
            os.fchmod(fd, self.dir_mode)
        if len(self.fds) >= self.limit:
            self.close()
        self.fds[rel_dir] = fd
        return fd

    def close(self):
        for fd in self.fds.values():
            os.close(fd)
        self.fds.clear()


class DestLock:
    """Exclusive, non-blocking lock for one recovery destination: `.<name>.<kind>.lock` beside it.
    A second restore of the same destination is refused at once (never queued); the final
    publication is ALSO no-replace (renameat2), so even a lock bypassed by a racing process cannot
    make two restores publish into, or merge with, the same destination."""

    def __init__(self, parent_fd: int, name: str, kind: str = "restore"):
        self.parent_fd, self.lname = parent_fd, f".{name}.{kind}.lock"
        self.fd = os.open(self.lname, os.O_RDWR | os.O_CREAT | _O_NOFOLLOW | _O_CLOEXEC, 0o600, dir_fd=parent_fd)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.fd)
            raise DestinationRefused(f"another {kind} of this destination is in progress") from None

    def release(self):
        try:
            os.unlink(self.lname, dir_fd=self.parent_fd)
        except OSError:
            pass
        os.close(self.fd)


def check_modes(dir_mode: int, file_mode: int) -> None:
    if dir_mode & ~0o777 or file_mode & ~0o777:
        raise ValueError("modes may not carry setuid / setgid / sticky bits")
    if dir_mode & 0o002 or file_mode & 0o022:
        raise ValueError("restored media may not be world-writable (or group-writable files)")
    if file_mode & 0o111:
        raise ValueError("restored media files may not be executable")
    if dir_mode & 0o700 != 0o700 or file_mode & 0o600 != 0o600:
        raise ValueError("the owner needs rwx on directories and rw on files")


def free_bytes(path: Path) -> int:
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def prepare_destination(dest: Path) -> tuple[Path, str]:
    """(parent, name) of a recovery destination, refusing anything ambiguous. Nothing is created."""
    dest = Path(os.path.abspath(dest))
    name = dest.name
    if not name or name in (".", "..") or check_relpath(name):
        raise DestinationRefused(f"invalid recovery destination {str(dest)!r}")
    if os.path.lexists(dest):
        raise DestinationRefused(f"the recovery destination {dest} already exists: a restore never merges "
                                 "into, replaces or deletes an existing directory (choose a new path)")
    if not dest.parent.is_dir():
        raise DestinationRefused(f"the parent of the recovery destination ({dest.parent}) is not a directory")
    return dest.parent, name


def restore_archive(archive: Path, dest: Path, meta: dict, *, binding: dict,
                    dir_mode: int = DEFAULT_DIR_MODE, file_mode: int = DEFAULT_FILE_MODE,
                    reserve_bytes: int = 0, on_file=None, keep_inventory: bool = False) -> dict:
    """Extract the (already verified, clear-text) media archive into a NEW directory `dest`.

      1. refuse an existing destination (also an empty directory, also a dangling symlink), a
         destination another restore holds (lock), or too little free space (content + per-file
         block overhead + reserve_bytes);
      2. extract into a fresh 0700 staging directory beside `dest` (same filesystem), every
         directory / file created relative to its parent's fd, O_NOFOLLOW, files O_EXCL, with
         `file_mode` / `dir_mode` (never the archive's owners or permission bits);
      3. re-read and SHA-256 every extracted file FROM DISK (a verifier thread, pipelined with the
         extraction) and compare path, size and digest with the archive's inventory — whose own
         SHA-256, and the archive's, must equal the manifest's (exactly the verified artifact);
         then stat-walk the staging tree: nothing missing, nothing unexpected, no links or specials;
      4. flush the filesystem (syncfs) and publish with ONE renameat2(RENAME_NOREPLACE): the
         destination appears complete or not at all, and is never replaced.

    Any failure removes the staging directory (identity-checked) and leaves pre-existing data
    untouched; raises RestoreFailed (its .result says what happened, cleanup included)."""
    check_modes(dir_mode, file_mode)
    t0 = time.monotonic()
    parent, name = prepare_destination(dest)
    dest = parent / name
    result: dict = {"destination": str(dest), "published": False, "staging_cleanup": "not needed"}
    parent_fd = _open_dir(str(parent))
    lock = None
    staging = f".{name}.restore-{uuid.uuid4().hex[:12]}"
    identity = None
    try:
        lock = DestLock(parent_fd, name)
        if os.path.lexists(dest):
            raise DestinationRefused(f"the recovery destination {dest} already exists")
        need = int(meta.get("content_bytes") or 0) + 4096 * (int(meta.get("files") or 0) + int(meta.get("dirs") or 0)) \
            + int(reserve_bytes)
        have = free_bytes(parent)
        result["free_bytes_before"], result["required_bytes"] = have, need
        if have < need:
            raise DestinationRefused(f"not enough free space at {parent}: {have} bytes free, {need} required "
                                     f"(content + per-file overhead + {reserve_bytes} reserve)")
        arch_fd = os.open(archive, os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC)
        try:
            if not stat.S_ISREG(os.fstat(arch_fd).st_mode):
                raise RestoreFailed("the retained media archive is not a regular file")
            os.mkdir(staging, 0o700, dir_fd=parent_fd)
            st = os.lstat(staging, dir_fd=parent_fd)
            identity = (st.st_dev, st.st_ino)
            result["staging"] = str(parent / staging)
            sfd = _open_dir(staging, dir_fd=parent_fd)
            try:
                if (os.fstat(sfd).st_dev, os.fstat(sfd).st_ino) != identity:
                    raise RestoreFailed("the staging directory was replaced")
                stats = _extract(arch_fd, sfd, meta, binding=binding, dir_mode=dir_mode, file_mode=file_mode,
                                 on_file=on_file, keep_inventory=keep_inventory)
                result.update(stats)
                t_pub = time.monotonic()
                os.fchmod(sfd, dir_mode)
                _syncfs(sfd)
                result["sync_seconds"] = round(time.monotonic() - t_pub, 3)
            finally:
                os.close(sfd)
        finally:
            os.close(arch_fd)
        _renameat2_noreplace(parent_fd, staging, parent_fd, name)
        os.fsync(parent_fd)
        result["published"] = True
        result["atomic_publish"] = "renameat2(RENAME_NOREPLACE) of a fully verified staging directory"
        st = os.lstat(name, dir_fd=parent_fd)
        result["identity"] = [st.st_dev, st.st_ino]
        result["seconds"] = round(time.monotonic() - t0, 3)
        return result
    except BaseException as exc:
        if identity is not None and not result["published"]:
            try:
                remove_tree_at(parent_fd, staging, identity)
                result["staging_cleanup"] = "removed"
            except BaseException as cexc:  # noqa: BLE001 - reported, never hidden
                result["staging_cleanup"] = f"FAILED: {type(cexc).__name__}: {cexc}"
        result["seconds"] = round(time.monotonic() - t0, 3)
        if isinstance(exc, RestoreFailed):
            exc.result = {**exc.result, **result}
            if result["staging_cleanup"].startswith("FAILED"):
                raise RestoreFailed(f"{exc}; staging cleanup {result['staging_cleanup']}", exc.result) from exc
            raise
        if isinstance(exc, (MediaError, OSError, ValueError)):
            msg = f"{type(exc).__name__}: {exc}"
            if result["staging_cleanup"].startswith("FAILED"):
                msg += f"; staging cleanup {result['staging_cleanup']}"
            raise RestoreFailed(msg, result) from exc
        raise
    finally:
        if lock is not None:
            lock.release()
        os.close(parent_fd)


def _extract(arch_fd: int, sfd: int, meta: dict, *, binding: dict, dir_mode: int, file_mode: int,
             on_file=None, keep_inventory: bool = False) -> dict:
    t0 = time.monotonic()
    pf = _Prefetch(lambda n: os.read(arch_fd, n))
    cache = _DirCache(sfd, create=True, dir_mode=dir_mode)
    seen_dirs: set[str] = set()
    verified: dict[str, tuple[int, bytes]] = {}
    vq: queue.Queue = queue.Queue(256)
    verr: list = []

    def verifier():
        vcache = _DirCache(sfd, create=False)
        try:
            while True:
                item = vq.get()
                if item is None:
                    return
                if verr:
                    continue
                rel = item
                d, _, n = rel.rpartition("/")
                fd = os.open(n, os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=vcache.get(d))
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise RestoreFailed(f"{rel}: not a regular file after extraction")
                    h, size = hashlib.sha256(), 0
                    while True:
                        b = os.read(fd, CHUNK)
                        if not b:
                            break
                        h.update(b)
                        size += len(b)
                finally:
                    os.close(fd)
                verified[rel] = (size, h.digest())
        except BaseException as exc:  # noqa: BLE001
            verr.append(exc)
            while vq.get() is not None:
                pass
        finally:
            vcache.close()

    vt = threading.Thread(target=verifier, daemon=True)
    vt.start()
    count = 0

    def on_dir(rel):
        cache.get(rel)
        seen_dirs.add(rel)

    def on_member(rel, m, f):
        nonlocal count
        if verr:
            raise verr[0]
        d, _, n = rel.rpartition("/")
        dfd = cache.get(d)
        fd = os.open(n, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_CLOEXEC, 0o600, dir_fd=dfd)
        try:
            left = m.size
            while left:
                b = f.read(min(CHUNK, left))
                if not b:
                    raise UnsafeMember(f"member {rel[:120]!r} is truncated")
                try:
                    _write_all(fd, b)
                except OSError as exc:
                    raise RestoreFailed(f"writing {rel[:120]!r} failed: {exc.strerror or exc}") from None
                left -= len(b)
            os.fchmod(fd, file_mode)
        finally:
            os.close(fd)
        vq.put(rel)
        count += 1
        if on_file is not None:
            on_file(rel, count)

    try:
        try:
            raw_inv = _scan(pf, on_dir, on_member)
            pf.drain()
        finally:
            pf.close()
            vq.put(None)
            vt.join()
            cache.close()
    except BaseException:
        raise
    if pf.err is not None:
        raise RestoreFailed(f"reading the retained media archive failed: {pf.err}")
    if verr:
        raise verr[0] if isinstance(verr[0], MediaError) else RestoreFailed(f"post-extraction verification "
                                                                             f"failed: {verr[0]}")
    t_extract = time.monotonic() - t0
    inv = parse_inventory(raw_inv, binding=binding)
    errs = _expect_manifest(meta, archive_sha=pf.h.hexdigest(), archive_bytes=pf.n, inv=inv)
    if errs:
        raise RestoreFailed("the extracted archive is not the verified artifact: " + "; ".join(errs))
    cmp_ = _compare(verified, seen_dirs, inv)
    # The staging tree as it is on disk, stat only: exactly the inventory, nothing else.
    t1 = time.monotonic()
    on_disk_files, on_disk_dirs, odd = {}, set(), []

    def walk(dfd, rel=""):
        with os.scandir(dfd) as it:
            for e in it:
                child = f"{rel}/{e.name}" if rel else e.name
                st = e.stat(follow_symlinks=False)
                if stat.S_ISDIR(st.st_mode):
                    on_disk_dirs.add(child)
                    sub = _open_dir(e.name, dir_fd=dfd)
                    try:
                        walk(sub, child)
                    finally:
                        os.close(sub)
                elif stat.S_ISREG(st.st_mode):
                    on_disk_files[child] = st.st_size
                else:
                    odd.append(child)

    walk(sfd)
    disk_unexpected = [p for p in on_disk_files if p not in inv["files"]] + odd + \
        [d for d in on_disk_dirs if d not in inv["dirs"]]
    disk_missing = [p for p in inv["files"] if p not in on_disk_files] + [d for d in inv["dirs"] if d not in on_disk_dirs]
    disk_size = [p for p, s in on_disk_files.items() if p in inv["files"] and s != inv["files"][p][0]]
    stats = {"expected_files": inv["file_count"], "expected_bytes": inv["total_bytes"],
             "expected_dirs": inv["dir_count"],
             "files": len(on_disk_files), "dirs": len(on_disk_dirs),
             "bytes": sum(on_disk_files.values()),
             "sha256_verified": cmp_["sha256_verified"],
             "missing": cmp_["missing"] + len(disk_missing), "unexpected": cmp_["unexpected"] + len(disk_unexpected),
             "mismatched": cmp_["mismatched"] + len(disk_size),
             "dir_differences": cmp_["dirs_missing"] + cmp_["dirs_unexpected"],
             "archive_sha256": pf.h.hexdigest(), "archive_bytes": pf.n,
             "archive_matches_verified_artifact": True, "inventory_sha256": inv["sha256"],
             "extract_and_hash_seconds": round(t_extract, 3), "tree_check_seconds": round(time.monotonic() - t1, 3),
             "file_mode": oct(file_mode), "dir_mode": oct(dir_mode)}
    if stats["missing"] or stats["unexpected"] or stats["mismatched"] or stats["dir_differences"] \
            or stats["sha256_verified"] != inv["file_count"]:
        raise RestoreFailed(f"post-extraction verification failed: {stats['missing']} missing, "
                            f"{stats['unexpected']} unexpected, {stats['mismatched']} mismatched, "
                            f"{stats['dir_differences']} directory difference(s)", stats)
    if keep_inventory:
        stats["_inventory"] = {p: (s, d.hex()) for p, (s, d) in inv["files"].items()}
    return stats


# ---- command line ---------------------------------------------------------------------------------

def _manifest_media(manifest_path: Path) -> tuple[dict, dict, Path]:
    from PE.ops.backup.pg_backup import manifest_errors, safe_artifact, sha256
    m = json.loads(manifest_path.read_text())
    errs = manifest_errors(m)
    if errs:
        raise MediaError("malformed manifest: " + "; ".join(errs))
    media = m.get("media")
    if not media:
        raise MediaError("this backup set has no media artifact")
    if media.get("format") != ARCHIVE_FORMAT:
        raise MediaError("legacy media archive (no authenticated per-file inventory): per-file restoration "
                         "cannot be verified; restore it manually and treat it as unverified")
    f = safe_artifact(manifest_path.parent, media["file"])
    if f.stat().st_size != media["bytes"]:
        raise MediaError(f"{f.name}: size does not match the manifest")
    if sha256(f) != media["sha256"]:
        raise MediaError(f"{f.name}: encrypted SHA-256 does not match the manifest")
    return m, media, f


def binding_for(m: dict) -> dict:
    return {"set_id": m.get("set_id"), "service": m.get("service"), "database_sha256_plain": m.get("sha256_plain")}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("verify", "restore"))
    ap.add_argument("--manifest", required=True, type=Path)
    ap.add_argument("--dest", type=Path, help="restore: the NEW recovery directory (must not exist)")
    ap.add_argument("--passphrase-file-env", default="BACKUP_PASSPHRASE_FILE")
    ap.add_argument("--work-dir", type=Path, help="private directory for the retained clear-text archive "
                                                  "(default: a fresh one under TMPDIR)")
    ap.add_argument("--dir-mode", default=oct(DEFAULT_DIR_MODE))
    ap.add_argument("--file-mode", default=oct(DEFAULT_FILE_MODE))
    ap.add_argument("--reserve-gib", type=float, default=1.0, help="free space to leave untouched (GiB)")
    a = ap.parse_args(argv)
    from PE.ops.backup.pg_backup import _gpg_decrypt_cmd, check_passphrase_file
    out: dict = {"command": a.command, "manifest": a.manifest.name, "ok": False}
    pf = os.environ.get(a.passphrase_file_env, "")
    work = None
    t0 = time.monotonic()
    try:
        if a.command == "restore" and not a.dest:
            raise MediaError("--dest is required")
        if not pf:
            raise MediaError(f"{a.passphrase_file_env} must name the passphrase file: without it the media "
                             "archive cannot be decrypted and verified (nothing is restored)")
        check_passphrase_file(pf)
        m, media, f = _manifest_media(a.manifest)
        if a.command == "restore":
            dm, fm = int(a.dir_mode, 8), int(a.file_mode, 8)
            check_modes(dm, fm)
            prepare_destination(a.dest)
        work = Path(tempfile.mkdtemp(prefix="pe-media-", dir=str(a.work_dir) if a.work_dir else None))
        os.chmod(work, 0o700)
        keep = work / "media.tar.gz" if a.command == "restore" else None
        tv = time.monotonic()
        out["verify"] = verify_encrypted(f, media, _gpg_decrypt_cmd(f, pf), binding=binding_for(m), keep_as=keep,
                                         work_root=work)
        out["verify"]["seconds"] = round(time.monotonic() - tv, 3)
        if a.command == "restore":
            out["restore"] = restore_archive(keep, a.dest, media, binding=binding_for(m), dir_mode=dm, file_mode=fm,
                                             reserve_bytes=int(a.reserve_gib * (1 << 30)))
        out["ok"] = True
    except RestoreFailed as exc:
        out["error"] = str(exc)
        out["restore"] = exc.result
    except (MediaError, OSError, ValueError, RuntimeError) as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if work is not None:
            (work / "media.tar.gz").unlink(missing_ok=True)
            try:
                work.rmdir()
            except OSError as exc:
                out["ok"] = False
                out["cleanup_error"] = f"could not remove the private work directory {work}: {exc}"
    out["seconds"] = round(time.monotonic() - t0, 3)
    print(json.dumps(out, indent=2, default=str))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
