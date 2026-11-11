"""Uploaded-media archive: creation, verification, restoration (ops/backup/media_archive.py).

No PostgreSQL: archives are built on disk (tests/media_fixture.py) — real ones by create_archive,
hostile ones member by member — and gpg is the real gpg. Every refusal is checked to leave nothing
behind: no published destination, no staging directory, sentinel files byte-for-byte unchanged.
"""
from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import secrets
import stat
import subprocess
import tarfile
import threading
from pathlib import Path

import pytest

from PE.ops.backup import media_archive as MA
from PE.ops.backup import pg_backup

from .media_fixture import BINDING, build_archive, dirs_of, inventory_bytes, sample_media, tree_digest, write_tree


def _restore(arch: Path, meta: dict, dest: Path, **kw):
    return MA.restore_archive(arch, dest, meta, binding=BINDING, **kw)


def _leftovers(parent: Path) -> list[str]:
    return sorted(n for n in os.listdir(parent) if ".restore" in n or ".drill" in n)


def _real_archive(tmp_path: Path, files: dict[str, bytes], empty_dirs=()) -> tuple[Path, dict, Path]:
    src = tmp_path / "src"
    write_tree(src, files, empty_dirs)
    arch = tmp_path / "media.tar.gz"
    with open(arch, "wb") as f:
        res = MA.create_archive(src, f, binding=BINDING)
    meta = {**res["summary"], "sha256_plain": hashlib.sha256(arch.read_bytes()).hexdigest(),
            "bytes_plain": arch.stat().st_size}
    return arch, meta, src


# ---- names ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("bad", ["", "/etc/passwd", "../x", "a/../../x", "a/./b", "a//b", "a\\..\\x", "..\\x",
                                 "C:x", "c:/x", "a/\x00b", "a/\nb", "x/", "/", ".", "..", "a/" + "n" * 256,
                                 "\udcff"])
def test_unsafe_relative_paths_are_refused(bad):
    assert MA.check_relpath(bad) is not None


@pytest.mark.parametrize("good", ["a", "images/x.jpg", "trade/videos/a b.mp4", "ünï/cödé.webp", "a/.hidden", "a..b"])
def test_safe_relative_paths_are_accepted(good):
    assert MA.check_relpath(good) is None


def test_duplicate_and_conflicting_normalised_paths():
    ps = MA._PathSet()
    assert ps.add("a/b", False) is None
    assert "duplicate" in ps.add("a/b", False)
    assert ps.add("caf\u00e9", False) is None
    assert "normalisation" in ps.add("cafe\u0301", False)                # NFD of the same name
    assert "directory" in ps.add("a/b/c", False)                         # a/b is a file
    assert "file" in ps.add("a", False)                                  # a must be a directory


# ---- round trip ----------------------------------------------------------------------------------

def test_round_trip_restores_every_file_directory_and_name(tmp_path):
    files = sample_media()
    files["videos/large.bin"] = os.urandom(24 << 20)                   # spans many CHUNKs
    arch, meta, src = _real_archive(tmp_path, files, empty_dirs=["images/empty", "trade/empty"])
    dest = tmp_path / "out" / "uploads"
    dest.parent.mkdir()
    r = _restore(arch, meta, dest)
    assert r["published"] and r["files"] == r["expected_files"] == len(files) == r["sha256_verified"]
    assert r["bytes"] == r["expected_bytes"] == sum(len(b) for b in files.values())
    assert (r["missing"], r["unexpected"], r["mismatched"], r["dir_differences"]) == (0, 0, 0, 0)
    assert r["archive_sha256"] == meta["sha256_plain"] and r["archive_matches_verified_artifact"]
    assert tree_digest(dest) == tree_digest(src)
    assert (dest / "avatars/zero-byte.webp").stat().st_size == 0 and (dest / "images/empty").is_dir()
    assert _leftovers(dest.parent) == []


def test_modes_come_from_the_restore_never_from_the_archive(tmp_path):
    ti = tarfile.TarInfo("files/x.jpg")
    ti.size, ti.mode, ti.uid, ti.gid, ti.uname = 3, 0o6777, 0, 0, "root"
    meta = build_archive(tmp_path / "a.tgz", {"x.jpg": b"abc"}, dirs=[],
                         raw_members=[(ti, b"abc")])
    dest = tmp_path / "out"
    _restore(tmp_path / "a.tgz", meta, dest, dir_mode=0o750, file_mode=0o640)
    assert stat.S_IMODE((dest / "x.jpg").stat().st_mode) == 0o640
    assert stat.S_IMODE(dest.stat().st_mode) == 0o750
    assert (dest / "x.jpg").stat().st_uid == os.getuid()


@pytest.mark.parametrize("dm,fm", [(0o777, 0o640), (0o750, 0o666), (0o4750, 0o640), (0o750, 0o750), (0o550, 0o640)])
def test_unsafe_modes_are_refused(tmp_path, dm, fm):
    with pytest.raises(ValueError):
        MA.check_modes(dm, fm)


# ---- hostile archives ----------------------------------------------------------------------------

def _member(name, *, type_=tarfile.REGTYPE, data=b"x", linkname=""):
    ti = tarfile.TarInfo(name)
    ti.type, ti.linkname = type_, linkname
    ti.size = len(data) if type_ in (tarfile.REGTYPE, tarfile.AREGTYPE) else 0
    return ti, (data if ti.size else None)


HOSTILE = {
    "absolute": [_member("/etc/evil")],
    "traversal": [_member("files/../../evil")],
    "nested-traversal": [_member("files/a/../../../evil")],
    "backslash": [_member("files/..\\..\\evil")],
    "drive": [_member("files/C:evil")],
    "outside-prefix": [_member("other/evil")],
    "symlink": [_member("files/link", type_=tarfile.SYMTYPE, linkname="/etc/passwd")],
    "hardlink": [_member("files/hard", type_=tarfile.LNKTYPE, linkname="files/x")],
    "fifo": [_member("files/fifo", type_=tarfile.FIFOTYPE)],
    "chardev": [_member("files/dev", type_=tarfile.CHRTYPE)],
    "blockdev": [_member("files/blk", type_=tarfile.BLKTYPE)],
    "contiguous": [_member("files/cont", type_=tarfile.CONTTYPE)],
    "duplicate": [_member("files/x"), _member("files/x")],
    "nfc-conflict": [_member("files/caf\u00e9"), _member("files/cafe\u0301")],
    "file-dir-conflict": [_member("files/a"), _member("files/a/b")],
}


@pytest.mark.parametrize("case", sorted(HOSTILE))
def test_hostile_members_are_refused_and_nothing_is_written(tmp_path, case):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sentinel").write_bytes(b"keep me")
    before = tree_digest(tmp_path)
    meta = build_archive(tmp_path / "a.tgz", {"x": b"x"}, raw_members=HOSTILE[case])
    with pytest.raises(MA.MediaError):
        MA.verify_stream(open(tmp_path / "a.tgz", "rb").read, meta, binding=BINDING)
    dest = tmp_path / "dest"
    with pytest.raises(MA.RestoreFailed) as exc:
        _restore(tmp_path / "a.tgz", meta, dest)
    assert exc.value.result["staging_cleanup"] == "removed"
    assert not dest.exists() and _leftovers(tmp_path) == []
    after = tree_digest(tmp_path)
    after.pop("a.tgz")
    assert after == {k: v for k, v in before.items()}                   # nothing outside touched


def _corrupt_cases(tmp_path):
    files = {"images/a.jpg": b"A" * 1000, "videos/b.mp4": b"B" * 5000}
    dirs = dirs_of(files)
    good = inventory_bytes(files, dirs)
    yield "missing-member", dict(files=files, raw_members=[(_member("files/images", type_=tarfile.DIRTYPE)),
                                                           (_member("files/videos", type_=tarfile.DIRTYPE)),
                                                           _member("files/images/a.jpg", data=b"A" * 1000)],
                                 inventory=good)
    yield "unexpected-member", dict(files=files, inventory=good,
                                    extra=lambda tf: tf.addfile(*_as_add(_member("files/images/extra.jpg"))))
    yield "wrong-sha", dict(files={"images/a.jpg": b"Z" * 1000, "videos/b.mp4": b"B" * 5000}, inventory=good)
    yield "wrong-size", dict(files={"images/a.jpg": b"A" * 999, "videos/b.mp4": b"B" * 5000}, inventory=good)
    yield "no-inventory", dict(files=files, skip_inventory=True)
    yield "inventory-not-json", dict(files=files, inventory=b"{not json")
    yield "inventory-bad-entry", dict(files=files, inventory=inventory_bytes(files, dirs, files=[["images/a.jpg", "1000", "x"]]))
    yield "inventory-unsafe-path", dict(files=files, inventory=inventory_bytes(
        files, dirs, files=[["../a.jpg", 1000, hashlib.sha256(b"A" * 1000).hexdigest()]]))
    yield "inventory-duplicate", dict(files=files, inventory=inventory_bytes(
        files, dirs, files=[["images/a.jpg", 1000, hashlib.sha256(b"A" * 1000).hexdigest()]] * 2))
    yield "inventory-counts", dict(files=files, inventory=inventory_bytes(files, dirs, total_bytes=1))
    yield "inventory-other-set", dict(files=files, inventory=inventory_bytes(files, dirs, {**BINDING, "set_id": "other"}))
    yield "inventory-missing-dir", dict(files=files, inventory=inventory_bytes(files, ["images"]))
    yield "member-after-inventory", dict(files=files, raw_members=None, inventory=good,
                                         extra=None, _after=True)


def _as_add(pair):
    ti, data = pair
    return ti, (io.BytesIO(data) if data is not None else None)


@pytest.mark.parametrize("case", [c for c, _ in _corrupt_cases(Path("/nonexistent"))])
def test_corrupt_content_or_inventory_is_refused(tmp_path, case):
    kw = dict(dict(_corrupt_cases(tmp_path))[case])
    after = kw.pop("_after", False)
    path = tmp_path / "a.tgz"
    meta = build_archive(path, **kw)
    if after:                                                            # append a member after INVENTORY.json
        raw = path.read_bytes()
        import gzip as _gz
        body = _gz.decompress(raw)
        end = body.rfind(MA.INVENTORY_NAME.encode())
        assert end > 0
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
            src = tarfile.open(fileobj=io.BytesIO(body))
            for m in src.getmembers():
                tf.addfile(m, src.extractfile(m) if m.isfile() else None)
            ti = tarfile.TarInfo("files/late")
            ti.size = 1
            tf.addfile(ti, io.BytesIO(b"x"))
        path.write_bytes(_gz.compress(buf.getvalue(), 0))
        meta.update(sha256_plain=hashlib.sha256(path.read_bytes()).hexdigest(), bytes_plain=path.stat().st_size)
    if case in ("missing-member", "unexpected-member", "wrong-sha", "wrong-size"):
        meta["inventory_sha256"] = hashlib.sha256(kw["inventory"]).hexdigest()
        meta["files"], meta["content_bytes"] = 2, 6000
    with pytest.raises(MA.MediaError):
        MA.verify_stream(open(path, "rb").read, meta, binding=BINDING)
    dest = tmp_path / "dest"
    with pytest.raises(MA.RestoreFailed):
        _restore(path, meta, dest)
    assert not dest.exists() and _leftovers(tmp_path) == []


@pytest.mark.parametrize("how", ["truncate-half", "truncate-tail", "garbage", "not-gzip", "invalid-tar"])
def test_damaged_streams_are_refused(tmp_path, how):
    arch, meta, _ = _real_archive(tmp_path, {"images/a.jpg": os.urandom(300_000), "videos/b.mp4": os.urandom(300_000)})
    raw = arch.read_bytes()
    import gzip as _gz
    damaged = {"truncate-half": raw[: len(raw) // 2], "truncate-tail": raw[:-40],
               "garbage": raw[:2000] + os.urandom(2000) + raw[4000:], "not-gzip": os.urandom(len(raw)),
               "invalid-tar": _gz.compress(os.urandom(4096), 0)}[how]
    arch.write_bytes(damaged)
    with pytest.raises(MA.MediaError):
        MA.verify_stream(open(arch, "rb").read, meta, binding=BINDING)
    with pytest.raises(MA.RestoreFailed):
        _restore(arch, meta, tmp_path / "dest")
    assert not (tmp_path / "dest").exists() and _leftovers(tmp_path) == []


def test_a_different_but_valid_archive_is_not_the_verified_artifact(tmp_path):
    arch, meta, _ = _real_archive(tmp_path, {"images/a.jpg": b"one"})
    other = tmp_path / "other"
    other.mkdir()
    arch2, _meta2, _ = _real_archive(other, {"images/a.jpg": b"two"})
    with pytest.raises(MA.RestoreFailed, match="not the verified artifact"):
        _restore(arch2, meta, tmp_path / "dest")


# ---- destination safety ------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["empty-dir", "full-dir", "file", "dangling-symlink", "symlink-to-dir"])
def test_an_existing_destination_is_refused_and_left_untouched(tmp_path, kind):
    arch, meta, _ = _real_archive(tmp_path, {"images/a.jpg": b"abc"})
    dest = tmp_path / "uploads"
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "sentinel").write_bytes(b"untouched")
    if kind == "empty-dir":
        dest.mkdir()
    elif kind == "full-dir":
        dest.mkdir()
        (dest / "images").mkdir()
        (dest / "images" / "a.jpg").write_bytes(b"production bytes")
    elif kind == "file":
        dest.write_bytes(b"a file")
    elif kind == "dangling-symlink":
        dest.symlink_to(tmp_path / "nowhere")
    else:
        dest.symlink_to(other)
    before = tree_digest(tmp_path)
    with pytest.raises(MA.DestinationRefused):
        _restore(arch, meta, dest)
    assert tree_digest(tmp_path) == before and _leftovers(tmp_path) == []


def test_a_destination_appearing_mid_restore_is_not_replaced_or_merged(tmp_path):
    arch, meta, _ = _real_archive(tmp_path, {f"images/{i}.jpg": os.urandom(1000) for i in range(20)})
    dest = tmp_path / "uploads"

    def appear(rel, n):
        if n == 5:
            dest.mkdir()                                           # an empty dir: rename(2) WOULD replace it
            (dest / "racer").write_bytes(b"theirs")
    with pytest.raises(MA.RestoreFailed):
        _restore(arch, meta, dest, on_file=appear)
    assert sorted(os.listdir(dest)) == ["racer"] and (dest / "racer").read_bytes() == b"theirs"
    assert _leftovers(tmp_path) == []

    dest2 = tmp_path / "uploads2"

    def appear_empty(rel, n):
        if n == 5:
            dest2.mkdir()
    with pytest.raises(MA.RestoreFailed, match="appeared|exists"):
        _restore(arch, meta, dest2, on_file=appear_empty)
    assert os.listdir(dest2) == []                                    # still empty: never replaced


def test_concurrent_restores_of_one_destination_publish_exactly_one(tmp_path):
    arch, meta, src = _real_archive(tmp_path, {f"images/{i}.jpg": os.urandom(200_000) for i in range(30)})
    dest = tmp_path / "uploads"
    results, errors = [], []
    barrier = threading.Barrier(4)

    def go():
        barrier.wait()
        try:
            results.append(_restore(arch, meta, dest))
        except MA.MediaError as exc:
            errors.append(exc)
    ts = [threading.Thread(target=go) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(results) == 1 and len(errors) == 3
    assert tree_digest(dest) == tree_digest(src) and _leftovers(tmp_path) == []


def test_a_held_lock_refuses_a_second_restore_at_once(tmp_path):
    arch, meta, _ = _real_archive(tmp_path, {"images/a.jpg": b"abc"})
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    lock = MA.DestLock(fd, "uploads")
    try:
        with pytest.raises(MA.RestoreFailed, match="in progress"):
            _restore(arch, meta, tmp_path / "uploads")
    finally:
        lock.release()
        os.close(fd)
    assert not (tmp_path / "uploads").exists()


def test_a_write_failure_halfway_cleans_up_and_reports(tmp_path, monkeypatch):
    arch, meta, _ = _real_archive(tmp_path, {f"images/{i}.jpg": os.urandom(100_000) for i in range(40)})
    real, calls = MA._write_all, [0]

    def failing(fd, data):
        calls[0] += 1
        if calls[0] > 20:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(fd, data)
    monkeypatch.setattr(MA, "_write_all", failing)
    with pytest.raises(MA.RestoreFailed, match="No space left") as exc:
        _restore(arch, meta, tmp_path / "uploads")
    assert exc.value.result["staging_cleanup"] == "removed" and not exc.value.result["published"]
    assert not (tmp_path / "uploads").exists() and _leftovers(tmp_path) == []


def test_an_interruption_cleans_up(tmp_path):
    arch, meta, _ = _real_archive(tmp_path, {f"images/{i}.jpg": os.urandom(10_000) for i in range(40)})

    def interrupt(rel, n):
        if n == 10:
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        _restore(arch, meta, tmp_path / "uploads", on_file=interrupt)
    assert not (tmp_path / "uploads").exists() and _leftovers(tmp_path) == []


def test_insufficient_space_is_refused_before_anything_is_written(tmp_path):
    arch, meta, _ = _real_archive(tmp_path, {"images/a.jpg": b"abc"})
    with pytest.raises(MA.RestoreFailed, match="not enough free space"):
        _restore(arch, meta, tmp_path / "uploads", reserve_bytes=1 << 60)
    assert not (tmp_path / "uploads").exists() and _leftovers(tmp_path) == []


def test_a_cleanup_failure_is_reported_never_hidden(tmp_path, monkeypatch):
    arch, meta, _ = _real_archive(tmp_path, {"images/a.jpg": b"abc", "images/b.jpg": b"def"})
    meta = {**meta, "inventory_sha256": "0" * 64}                    # makes the restore fail late

    def broken(*a, **k):
        raise OSError(errno.EBUSY, "Device or resource busy")
    monkeypatch.setattr(MA, "remove_tree_at", broken)
    with pytest.raises(MA.RestoreFailed, match="staging cleanup FAILED") as exc:
        _restore(arch, meta, tmp_path / "uploads")
    assert exc.value.result["staging_cleanup"].startswith("FAILED") and not exc.value.result["published"]
    assert not (tmp_path / "uploads").exists()


def test_a_symlink_planted_in_staging_cannot_redirect_extraction(tmp_path):
    files = {"a/1.jpg": b"1", "b/2.jpg": b"2", "b/c/3.jpg": b"3"}
    arch, meta, _ = _real_archive(tmp_path, files)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sentinel").write_bytes(b"keep")

    def plant(rel, n):
        if rel == "a/1.jpg":
            staging = [p for p in tmp_path.iterdir() if ".uploads.restore-" in p.name][0]
            os.symlink(outside, staging / "b")                         # before b/ is created
    with pytest.raises(MA.RestoreFailed):
        _restore(arch, meta, tmp_path / "uploads", on_file=plant)
    assert sorted(os.listdir(outside)) == ["sentinel"] and (outside / "sentinel").read_bytes() == b"keep"
    assert not (tmp_path / "uploads").exists() and _leftovers(tmp_path) == []


def test_remove_tree_at_refuses_a_directory_it_did_not_create(tmp_path):
    (tmp_path / "x").mkdir()
    st = (tmp_path / "x").stat()
    (tmp_path / "x").rename(tmp_path / "moved")                        # ours, moved away
    (tmp_path / "x").mkdir()                                           # same name, another inode
    (tmp_path / "x" / "keep").write_bytes(b"k")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(MA.MediaError, match="refusing"):
            MA.remove_tree_at(fd, "x", (st.st_dev, st.st_ino))
        os.symlink(tmp_path / "moved", tmp_path / "link")
        with pytest.raises(MA.MediaError, match="refusing"):
            MA.remove_tree_at(fd, "link", (st.st_dev, st.st_ino))         # never through a symlink
    finally:
        os.close(fd)
    assert (tmp_path / "x" / "keep").exists() and (tmp_path / "moved").is_dir()


# ---- source changes during the backup --------------------------------------------------------------

@pytest.mark.parametrize("change", ["add", "remove", "truncate", "modify-same-size", "grow", "replace", "mkdir"])
def test_a_source_change_during_archiving_fails_the_archive(tmp_path, change):
    src = tmp_path / "src"
    files = {f"images/{i:02d}.jpg": os.urandom(50_000) for i in range(10)}
    write_tree(src, files)
    target = src / "images" / "08.jpg"                                 # not yet read when the hook fires

    def mutate(rel):
        if rel != "images/02.jpg":
            return
        if change == "add":
            (src / "images" / "new.jpg").write_bytes(b"new")
        elif change == "remove":
            target.unlink()
        elif change == "truncate":
            os.truncate(target, 10)
        elif change == "modify-same-size":
            (src / "images" / "00.jpg").write_bytes(os.urandom(50_000))     # ALREADY read
        elif change == "grow":
            with open(target, "ab") as f:
                f.write(b"more")
        elif change == "replace":
            (src / "images" / "tmp").write_bytes(os.urandom(50_000))
            os.replace(src / "images" / "tmp", target)
        else:
            (src / "videos").mkdir()
    with pytest.raises(MA.SourceChanged):
        MA.create_archive(src, io.BytesIO(), binding=BINDING, on_file=mutate)


@pytest.mark.parametrize("offset", [0, 4 << 20])
def test_a_change_while_a_file_is_being_read_never_yields_a_silently_wrong_archive(tmp_path, monkeypatch, offset):
    """A same-size rewrite during the read. offset 0 rewrites bytes ALREADY archived: the archive would
    differ from the file, so the run MUST fail — by the timestamps, or, when the rewrite lands in the
    same coarse timestamp tick as the file's creation, by the re-hash of recently modified files.
    offset 4 MiB rewrites bytes not yet read: the run either fails, or (same tick: nothing observable)
    the archive holds exactly the file's final content — never a mixture that matches neither."""
    src = tmp_path / "src"
    write_tree(src, {"videos/big.mp4": os.urandom(5 << 20)})
    real = MA._read_exact
    done = [False]

    def during(fd, n):
        b = real(fd, n)
        if not done[0]:
            done[0] = True
            with open(src / "videos/big.mp4", "r+b") as f:             # same size, new bytes
                f.seek(offset)
                f.write(b"X" * 1000)
        return b
    monkeypatch.setattr(MA, "_read_exact", during)
    out = io.BytesIO()
    if offset == 0:
        with pytest.raises(MA.SourceChanged):
            MA.create_archive(src, out, binding=BINDING)
        return
    try:
        r = MA.create_archive(src, out, binding=BINDING)
    except MA.SourceChanged:
        return
    final = hashlib.sha256((src / "videos/big.mp4").read_bytes()).hexdigest()
    assert r["inventory"]["videos/big.mp4"][1] == final


@pytest.mark.parametrize("kind", ["symlink", "fifo", "socket"])
def test_unsupported_source_entries_fail_the_archive(tmp_path, kind):
    src = tmp_path / "src"
    write_tree(src, {"images/a.jpg": b"a"})
    if kind == "symlink":
        os.symlink("/etc/passwd", src / "images" / "link.jpg")
    elif kind == "fifo":
        os.mkfifo(src / "images" / "pipe")
    else:
        import socket
        s = socket.socket(socket.AF_UNIX)
        cwd = os.getcwd()
        os.chdir(src / "images")                                       # the full path exceeds sun_path
        try:
            s.bind("sock")
        finally:
            os.chdir(cwd)
            s.close()
    with pytest.raises(MA.UnsupportedSource):
        MA.create_archive(src, io.BytesIO(), binding=BINDING)


def test_deep_nesting_and_many_small_files(tmp_path):
    files = {"/".join(f"d{i}" for i in range(60)) + "/leaf": b"deep"}
    files.update({f"avatars/{i:04d}.png": os.urandom(i % 97) for i in range(2000)})
    arch, meta, src = _real_archive(tmp_path, files)
    r = _restore(arch, meta, tmp_path / "uploads")
    assert r["sha256_verified"] == len(files) and tree_digest(tmp_path / "uploads") == tree_digest(src)


# ---- gpg: the encrypted artifact ----------------------------------------------------------------

@pytest.fixture
def passphrase(tmp_path):
    p = tmp_path / "pf"
    p.write_text(secrets.token_urlsafe(24))
    p.chmod(0o600)
    return str(p)


def _encrypted(tmp_path, passphrase, files) -> tuple[Path, dict]:
    src = tmp_path / "src"
    write_tree(src, files)
    enc = tmp_path / "m.media.tar.gz.gpg"
    res = MA.write_encrypted_archive(src, enc, ["gpg", *pg_backup.MEDIA_GPG_ARGS, "--passphrase-file", passphrase,
                                                "--output", str(enc)], binding=BINDING)
    return enc, res["summary"]


def test_encrypted_round_trip_retains_exactly_the_verified_bytes(tmp_path, passphrase):
    files = sample_media()
    enc, meta = _encrypted(tmp_path, passphrase, files)
    raw = enc.read_bytes()
    assert raw[:1] in (b"\x8c", b"\xc3") and b"INVENTORY" not in raw and b"avatars" not in raw
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    keep = work / "kept.tar.gz"
    r = MA.verify_encrypted(enc, meta, pg_backup._gpg_decrypt_cmd(enc, passphrase), binding=BINDING,
                            keep_as=keep, work_root=work)
    assert r["state"] == "verified" and r["sha256_verified"] == len(files)
    assert hashlib.sha256(keep.read_bytes()).hexdigest() == meta["sha256_plain"]
    assert stat.S_IMODE(keep.stat().st_mode) == 0o600 and os.listdir(work) == ["kept.tar.gz"]
    out = MA.restore_archive(keep, tmp_path / "uploads", meta, binding=BINDING)
    assert out["archive_sha256"] == meta["sha256_plain"] and out["sha256_verified"] == len(files)


@pytest.mark.parametrize("how", ["wrong-passphrase", "ciphertext-flipped", "plaintext-sha"])
def test_encrypted_failures_are_refused_and_leave_no_clear_text(tmp_path, passphrase, how):
    enc, meta = _encrypted(tmp_path, passphrase, {"images/a.jpg": os.urandom(200_000)})
    pf = passphrase
    if how == "wrong-passphrase":
        pf = str(tmp_path / "wrong")
        Path(pf).write_text("not-it")
        os.chmod(pf, 0o600)
    elif how == "ciphertext-flipped":
        b = bytearray(enc.read_bytes())
        b[len(b) // 2] ^= 0xFF
        enc.write_bytes(bytes(b))
    else:
        meta = {**meta, "sha256_plain": "0" * 64}
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    with pytest.raises(MA.MediaError):
        MA.verify_encrypted(enc, meta, pg_backup._gpg_decrypt_cmd(enc, pf), binding=BINDING,
                            keep_as=work / "kept", work_root=work)
    assert os.listdir(work) == []                                      # no clear text survives


def test_the_media_cli_refuses_without_a_passphrase(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("BACKUP_PASSPHRASE_FILE", raising=False)
    (tmp_path / "x.manifest.json").write_text("{}")
    assert MA.main(["restore", "--manifest", str(tmp_path / "x.manifest.json"), "--dest", str(tmp_path / "d")]) == 1
    out = json.loads(capsys.readouterr().out)
    assert not out["ok"] and "passphrase" in out["error"] and not (tmp_path / "d").exists()


def test_database_only_verification_never_touches_media_code(tmp_path, monkeypatch):
    """A set without media: verify_set must not call into the media verifier at all."""
    def boom(*a, **k):
        raise AssertionError("media code ran for a database-only set")
    monkeypatch.setattr(MA, "verify_encrypted", boom)
    monkeypatch.setattr(MA, "write_encrypted_archive", boom)
    man = tmp_path / "s.manifest.json"
    dump = tmp_path / "s.dump.gpg"
    dump.write_bytes(b"x")
    man.write_text(json.dumps({"file": dump.name, "sha256": hashlib.sha256(b"x").hexdigest(),
                               "sha256_plain": "0" * 64, "bytes": 1, "media": None}))
    v = pg_backup.verify_set(man, None)
    assert v["state"] == "incomplete" and "media" not in v


def test_manifest_validation_of_the_media_entry():
    base = {"file": "s.dump.gpg", "sha256": "0" * 64, "sha256_plain": "0" * 64, "bytes": 1, "set_id": "s"}
    media = {"file": "s.media.tar.gz.gpg", "sha256": "0" * 64, "sha256_plain": "0" * 64, "bytes": 1,
             "format": MA.ARCHIVE_FORMAT, "files": 1, "dirs": 0, "content_bytes": 1, "bytes_plain": 1,
             "inventory_sha256": "0" * 64}
    assert pg_backup.manifest_errors({**base, "media": media}) == []
    for k, v in (("format", "x"), ("files", -1), ("content_bytes", "1"), ("inventory_sha256", "zz"),
                 ("file", "../s.media.tar.gz.gpg"), ("file", "s.media.tar.gz")):
        assert pg_backup.manifest_errors({**base, "media": {**media, k: v}}), (k, v)
    assert pg_backup.manifest_errors({**base, "set_id": None, "media": media})


def test_main_serves_uploads_from_upload_dir(tmp_path):
    """The /uploads mount and the upload endpoints share ONE root: UPLOAD_DIR (a recovered deployment
    points it at the restored media; it must not silently serve the process directory's uploads/)."""
    root = tmp_path / "restored"
    root.mkdir()
    code = ("import sys; from PE.ops.backup.app_check import uploads_mount_root; import PE.weespas.main as m; "
            "print(uploads_mount_root(m.app))")
    env = {**os.environ, "UPLOAD_DIR": str(root)}
    r = subprocess.run([__import__("sys").executable, "-c", code], env=env, capture_output=True, text=True,
                       cwd=str(tmp_path), timeout=300)
    assert r.returncode == 0, r.stderr[-1500:]
    assert r.stdout.strip().splitlines()[-1] == os.path.realpath(root)
    assert not (tmp_path / "uploads").exists()


def test_the_database_only_path_does_not_import_the_media_code():
    """pg_backup repeats two media constants so that importing it (every database-only backup and
    verification) does not load media_archive; they must agree with the module's own."""
    assert pg_backup.MEDIA_ARCHIVE_FORMAT == MA.ARCHIVE_FORMAT
    assert pg_backup.MEDIA_DEFAULT_COMPRESS_LEVEL == MA.DEFAULT_COMPRESS_LEVEL
    code = "import sys, PE.ops.backup.pg_backup; print('PE.ops.backup.media_archive' in sys.modules)"
    r = subprocess.run([__import__("sys").executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and r.stdout.strip() == "False", r.stderr[-800:]
