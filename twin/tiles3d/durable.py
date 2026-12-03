"""Publishing files so that an interruption can never leave a half-written file under a final name.

`publish` writes the bytes to a temporary file IN THE DESTINATION DIRECTORY, flushes and fsyncs it, reads it back and
compares its SHA-256 with the bytes that were meant to be written, renames it over the final name (atomic on POSIX)
and fsyncs the directory. Only then does the caller record the file as complete (builder journal). The interrupted
build of 2026-12-03 left 29 zero-filled / empty tiles under their final names next to journal lines that said they
were complete (README "History"): with this order a crash leaves either the old state or the whole new file, and a
journal line is never ahead of the data it describes.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from . import Tiles3DError

TMP_SUFFIX = ".m6tmp"


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:                      # a filesystem that cannot fsync a directory: the rename is still atomic
        pass
    finally:
        os.close(fd)


def publish(path: Path, data: bytes) -> str:
    """Atomically and durably create/replace `path` with `data`; returns the SHA-256 of what is on disk."""
    path = Path(path)
    want = hashlib.sha256(data).hexdigest()
    tmp = path.with_name(f".{path.name}.{os.getpid()}{TMP_SUFFIX}")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        got = sha256_file(tmp)
        if got != want or tmp.stat().st_size != len(data):
            raise Tiles3DError(f"{path.name}: the bytes read back differ from the bytes written (storage fault)")
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    _fsync_dir(path.parent)
    return want


def publish_json(path: Path, obj) -> str:
    return publish(path, (json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))


def append_line(path: Path, obj) -> None:
    """Append one JSON line and fsync: the journal line exists only after the data it describes is durable."""
    line = (json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    new = not Path(path).exists()
    with open(path, "ab") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())
    if new:
        _fsync_dir(Path(path).parent)


def read_lines(path: Path) -> tuple[list, int]:
    """JSON lines of a journal -> (records, number of unreadable lines). A torn last line (interrupted append) is
    not an error: it is counted and ignored, and the tile it would have described is simply not complete."""
    records, torn = [], 0
    if not Path(path).is_file():
        return records, torn
    with open(path, "rb") as fh:
        for raw in fh:
            if not raw.endswith(b"\n"):
                torn += 1
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                torn += 1
                continue
            if isinstance(rec, dict):
                records.append(rec)
            else:
                torn += 1
    return records, torn


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def remove_stale_temporaries(directory: Path) -> int:
    """Delete this module's leftover temporary files in `directory` (never anything else); returns how many."""
    n = 0
    if Path(directory).is_dir():
        for p in Path(directory).iterdir():
            if p.name.startswith(".") and p.name.endswith(TMP_SUFFIX) and p.is_file():
                p.unlink()
                n += 1
    return n
