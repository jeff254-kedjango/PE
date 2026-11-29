"""The media archive READER pipeline (media_archive._Prefetch): read → SHA-256 (+ tee) → bounded
inflate, three threads behind bounded queues, feeding tarfile in plain stream mode.

The previous reader handed the gzip stream to tarfile's `r|gz`, whose decompress() call has no
max_length: one highly compressible 1 MiB block of a hostile archive could expand to ~1 GiB in a
single call. Inflation is now bounded per call (max_length = CHUNK), the gzip trailer is enforced,
and data after the gzip member is refused.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import secrets
import subprocess
import sys
import tarfile
import textwrap
from pathlib import Path

import pytest

from PE.ops.backup import media_archive as MA
from PE.ops.backup import pg_backup

from .media_fixture import BINDING, sample_media, tree_digest, write_tree


def _archive(tmp_path: Path, files: dict) -> tuple[Path, dict, Path]:
    src = tmp_path / "src"
    write_tree(src, files)
    arch = tmp_path / "a.tar.gz"
    with open(arch, "wb") as f:
        r = MA.create_archive(src, f, binding=BINDING)
    meta = {**r["summary"], "sha256_plain": hashlib.sha256(arch.read_bytes()).hexdigest(),
            "bytes_plain": arch.stat().st_size}
    return arch, meta, src


def test_inflation_is_bounded_against_a_decompression_bomb(tmp_path):
    """1 GiB of zeros gzip-9 compressed (≈1 MiB): verifying it must stay within a small RSS."""
    bomb = tmp_path / "bomb.tar.gz"
    with gzip.open(bomb, "wb", compresslevel=9) as g:
        z = b"\0" * (1 << 20)
        for _ in range(1024):
            g.write(z)
    assert bomb.stat().st_size < 2 << 20
    meta = {"sha256_plain": hashlib.sha256(bomb.read_bytes()).hexdigest(), "bytes_plain": bomb.stat().st_size}
    code = textwrap.dedent(f"""
        import os, resource
        from PE.ops.backup import media_archive as MA
        fd = os.open({str(bomb)!r}, os.O_RDONLY)
        try:
            MA.verify_stream(lambda n: os.read(fd, n), {json.dumps(meta)}, binding={{}})
            print("ACCEPTED")
        except MA.MediaError as e:
            print("REFUSED", type(e).__name__)
        # The child's OWN peak: VmHWM belongs to the address space created by exec. ru_maxrss does not — Linux
        # carries the parent's peak RSS over fork/exec, so it reported the size of the pytest process that started
        # this child (≈390 MiB late in a full suite run) however little the verification itself used.
        hwm = [l for l in open("/proc/self/status") if l.startswith("VmHWM:")][0].split()[1]
        print("PEAK_KB", hwm, "INHERITED_MAXRSS_KB", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    """)
    # ballast makes this process large (as it is at the end of a full run): the bound must hold regardless
    ballast = bytearray(256 << 20)
    ballast[::4096] = b"\1" * len(ballast[::4096])
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=600)
    finally:
        del ballast
    assert "REFUSED" in r.stdout, r.stdout + r.stderr                 # no inventory: never verified
    peak_kb = int(r.stdout.split("PEAK_KB")[1].split()[0])
    assert 0 < peak_kb < 200 * 1024, r.stdout                           # ≪ 1 GiB: never buffered


@pytest.mark.parametrize("damage", ["trailing-garbage", "second-member", "cut-trailer", "cut-mid"])
def test_gzip_framing_damage_is_refused(tmp_path, damage):
    arch, meta, _ = _archive(tmp_path, {"images/a.jpg": os.urandom(300_000)})
    raw = arch.read_bytes()
    raw = {"trailing-garbage": raw + b"junk", "second-member": raw + gzip.compress(b"x"),
           "cut-trailer": raw[:-4], "cut-mid": raw[: len(raw) // 2]}[damage]
    arch.write_bytes(raw)
    meta = {**meta, "sha256_plain": hashlib.sha256(raw).hexdigest(), "bytes_plain": len(raw)}
    fd = os.open(arch, os.O_RDONLY)
    try:
        with pytest.raises(MA.MediaError):
            MA.verify_stream(lambda n: os.read(fd, n), meta, binding=BINDING)
    finally:
        os.close(fd)
    with pytest.raises(MA.RestoreFailed):
        MA.restore_archive(arch, tmp_path / "dest", meta, binding=BINDING)
    assert not (tmp_path / "dest").exists()


def test_a_reader_failure_surfaces_as_a_media_error(tmp_path):
    arch, meta, _ = _archive(tmp_path, {"images/a.jpg": os.urandom(3 * MA.CHUNK)})
    fd = os.open(arch, os.O_RDONLY)
    calls = [0]

    def flaky(n):
        calls[0] += 1
        if calls[0] == 2:
            raise OSError(5, "Input/output error")
        return os.read(fd, n)
    try:
        with pytest.raises(MA.MediaError, match="Input/output error"):
            MA.verify_stream(flaky, meta, binding=BINDING)
    finally:
        os.close(fd)


def test_verify_and_restore_through_gpg_with_the_threaded_reader(tmp_path):
    pf = tmp_path / "pf"
    pf.write_text(secrets.token_urlsafe(24))
    pf.chmod(0o600)
    src = tmp_path / "src"
    files = sample_media()
    files["videos/big.mp4"] = os.urandom(5 * MA.CHUNK + 999)
    write_tree(src, files)
    enc = tmp_path / "m.media.tar.gz.gpg"
    s = MA.write_encrypted_archive(src, enc, ["gpg", *pg_backup.MEDIA_GPG_ARGS, "--passphrase-file", str(pf),
                                              "--output", str(enc)], binding=BINDING)["summary"]
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    v = MA.verify_encrypted(enc, s, pg_backup._gpg_decrypt_cmd(enc, str(pf)), binding=BINDING,
                            keep_as=work / "kept", work_root=work)
    assert v["state"] == "verified" and v["sha256_verified"] == len(files)
    assert hashlib.sha256((work / "kept").read_bytes()).hexdigest() == s["sha256_plain"]
    r = MA.restore_archive(work / "kept", tmp_path / "uploads", s, binding=BINDING)
    assert r["sha256_verified"] == len(files) and tree_digest(tmp_path / "uploads") == tree_digest(src)


def test_the_reader_yields_exactly_the_tar_stream(tmp_path):
    arch, _meta, _ = _archive(tmp_path, {f"images/{i}.jpg": os.urandom(70_000) for i in range(40)})
    raw = arch.read_bytes()
    fd = os.open(arch, os.O_RDONLY)
    pf = MA._Prefetch(lambda n: os.read(fd, n))
    out = io.BytesIO()
    try:
        while (b := pf.read(MA.CHUNK)):
            out.write(b)
    finally:
        pf.close()
        os.close(fd)
    assert out.getvalue() == gzip.decompress(raw)
    assert pf.h.hexdigest() == hashlib.sha256(raw).hexdigest() and pf.n == len(raw)
    with tarfile.open(fileobj=io.BytesIO(out.getvalue())) as tf:
        assert len(tf.getmembers()) == 40 + 1 + 1                     # files + images/ + INVENTORY.json
