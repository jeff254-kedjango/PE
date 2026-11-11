"""In-process OpenPGP symmetric encryption of the media artifact (ops/backup/openpgp_sym.py) and the
rebuilt archive pipeline (media_archive: stored-block gzip writer, threaded hashing, inflate stage).

Compatibility is proven against the REAL gpg in both directions; integrity failures against
deliberately damaged ciphertext; the archive stream byte for byte against tarfile's own output.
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
import zlib
from pathlib import Path

import pytest

from PE.ops.backup import media_archive as MA
from PE.ops.backup import openpgp_sym as OP
from PE.ops.backup import pg_backup

from .media_fixture import BINDING, sample_media, tree_digest, write_tree


@pytest.fixture
def pf(tmp_path):
    p = tmp_path / "passphrase"
    p.write_text(secrets.token_urlsafe(24) + "\n")                   # trailing newline: gpg ignores it
    p.chmod(0o600)
    return str(p)


def _gpg_decrypt(path: Path, pf: str) -> subprocess.CompletedProcess:
    return subprocess.run(["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase-file", pf,
                           "--decrypt", str(path)], capture_output=True)


def _ours(data: bytes, pf: str, path: Path) -> Path:
    with open(path, "wb") as f:
        e = OP.Encryptor(OP.read_passphrase(pf), lambda parts: OP.writev_all(f.fileno(), parts))
        for i in range(0, len(data), 700_001):
            e.write(data[i:i + 700_001])
        f.flush()
        e.close()
    return path


def _decrypt_all(path: Path, pf: str, size: int = 1 << 20) -> bytes:
    fd = os.open(path, os.O_RDONLY)
    try:
        d = OP.Decryptor(fd, OP.read_passphrase(pf))
        out = []
        while (b := d.read(size)):
            out.append(b)
        return b"".join(out)
    finally:
        os.close(fd)


SIZES = [0, 1, 511, 512, OP.PARTIAL - 1, OP.PARTIAL, OP.PARTIAL + 1, 3 * OP.PARTIAL - 6, 5_000_003]


@pytest.mark.parametrize("n", SIZES)
def test_gpg_decrypts_what_we_encrypt(tmp_path, pf, n):
    data = os.urandom(n)
    r = _gpg_decrypt(_ours(data, pf, tmp_path / "m.gpg"), pf)
    assert r.returncode == 0 and r.stdout == data, r.stderr[-300:]


@pytest.mark.parametrize("n", SIZES)
@pytest.mark.parametrize("source", ["file", "stdin"])
def test_we_decrypt_what_gpg_encrypts(tmp_path, pf, n, source):
    data = os.urandom(n)
    out = tmp_path / "g.gpg"
    args = ["gpg", *pg_backup.MEDIA_GPG_ARGS, "--passphrase-file", pf, "--output", str(out)]
    if source == "file":
        (tmp_path / "plain").write_bytes(data)
        subprocess.run(args + [str(tmp_path / "plain")], check=True)
    else:
        subprocess.run(args, input=data, check=True)                # partial lengths, as the old backup wrote
    assert _decrypt_all(out, pf) == data


def test_the_message_has_the_parameters_the_backup_requires(tmp_path, pf):
    p = _ours(b"x" * 100, pf, tmp_path / "m.gpg")
    r = subprocess.run(["gpg", "--batch", "--list-packets", "--pinentry-mode", "loopback", "--passphrase-file", pf,
                        str(p)], capture_output=True, text=True)
    text = r.stdout + r.stderr
    assert r.returncode == 0, text
    # AES-256 (9), no AEAD, iterated+salted S2K (3) with SHA-512 (10), 65 011 712 bytes, SHA-1 MDC
    assert "symkey enc packet: version 4, cipher 9, aead 0,s2k 3, hash 10" in text
    assert "count 65011712 (255)" in text and "mdc_method: 2" in text
    assert "AES256.CFB encrypted data" in text and "mode b (62)" in text


def test_each_message_uses_a_fresh_salt_and_prefix(tmp_path, pf):
    a = _ours(b"same", pf, tmp_path / "a").read_bytes()
    b = _ours(b"same", pf, tmp_path / "b").read_bytes()
    assert a != b and a[4:12] != b[4:12]                             # salt differs, so does the key


@pytest.mark.parametrize("where", ["salt", "prefix", "middle", "mdc", "last-byte"])
def test_any_modification_is_detected(tmp_path, pf, where):
    raw = bytearray(_ours(os.urandom(3 * OP.PARTIAL + 99), pf, tmp_path / "m").read_bytes())
    i = {"salt": 6, "prefix": 20, "middle": len(raw) // 2, "mdc": len(raw) - 10, "last-byte": len(raw) - 1}[where]
    raw[i] ^= 0x01
    (tmp_path / "m").write_bytes(bytes(raw))
    with pytest.raises((OP.IntegrityError, OP.WrongPassphrase)):
        _decrypt_all(tmp_path / "m", pf)
    assert _gpg_decrypt(tmp_path / "m", pf).returncode != 0          # gpg agrees


@pytest.mark.parametrize("damage", ["truncated", "trailing-data", "empty"])
def test_truncation_and_trailing_data_are_refused(tmp_path, pf, damage):
    raw = _ours(os.urandom(2 * OP.PARTIAL), pf, tmp_path / "m").read_bytes()
    raw = {"truncated": raw[:-5000], "trailing-data": raw + b"\xc0\x00", "empty": b""}[damage]
    (tmp_path / "m").write_bytes(raw)
    with pytest.raises(OP.OpenPGPError):
        _decrypt_all(tmp_path / "m", pf)


def test_a_wrong_passphrase_is_refused_before_any_data(tmp_path, pf):
    p = _ours(os.urandom(1000), pf, tmp_path / "m")
    wrong = tmp_path / "wrong"
    wrong.write_text("not the passphrase")
    fd = os.open(p, os.O_RDONLY)
    try:
        with pytest.raises(OP.WrongPassphrase):
            OP.Decryptor(fd, OP.read_passphrase(str(wrong)))
    finally:
        os.close(fd)


def test_a_compressed_gpg_message_is_not_handled_and_verify_falls_back_to_gpg(tmp_path, pf):
    src = tmp_path / "src"
    write_tree(src, {"images/a.jpg": os.urandom(30_000), "avatars/b.png": b"png"})
    tarp = tmp_path / "a.tgz"
    with open(tarp, "wb") as f:
        r = MA.create_archive(src, f, binding=BINDING)
    meta = {**r["summary"], "sha256_plain": hashlib.sha256(tarp.read_bytes()).hexdigest(),
            "bytes_plain": tarp.stat().st_size}
    enc = tmp_path / "c.gpg"                                         # gpg's default: ZIP-compressed packet
    subprocess.run(["gpg", "--batch", "--yes", "--quiet", "--pinentry-mode", "loopback", "--symmetric",
                    "--cipher-algo", "AES256", "--passphrase-file", pf, "--output", str(enc), str(tarp)], check=True)
    fd = os.open(enc, os.O_RDONLY)
    try:
        with pytest.raises(OP.NotHandled):
            OP.Decryptor(fd, OP.read_passphrase(pf))
    finally:
        os.close(fd)
    v = MA.verify_encrypted(enc, meta, pg_backup._gpg_decrypt_cmd(enc, pf), binding=BINDING, passphrase_file=pf)
    assert v["state"] == "verified" and v["decryption"] == "gpg"


# ---- the archive pipeline ------------------------------------------------------------------------------

def _tarfile_reference(src: Path, binding: dict) -> bytes:
    """What the PREVIOUS writer (tarfile.addfile over a GzipFile) produced, decompressed: the tar stream
    for the same tree and the same inventory."""
    out = io.BytesIO()
    MA.create_archive(src, out, binding=binding)                     # our stream, for the inventory bytes
    ours = gzip.decompress(out.getvalue())
    ref = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(ours), mode="r:") as tin, \
            tarfile.open(fileobj=ref, mode="w", format=tarfile.PAX_FORMAT, encoding="utf-8") as tout:
        for m in tin.getmembers():
            tout.addfile(m, tin.extractfile(m) if m.isfile() else None)
    return ours, ref.getvalue()


def test_the_tar_stream_is_byte_identical_to_tarfiles_and_gzip_accepts_it(tmp_path):
    src = tmp_path / "src"
    files = sample_media()
    files["videos/big.mp4"] = os.urandom(3 * MA.CHUNK + 12345)       # crosses stored-block / CHUNK limits
    write_tree(src, files, empty_dirs=["images/empty"])
    ours, ref = _tarfile_reference(src, BINDING)
    assert ours == ref
    out = io.BytesIO()
    MA.create_archive(src, out, binding=BINDING)
    p = tmp_path / "a.tar.gz"
    p.write_bytes(out.getvalue())
    assert subprocess.run(["gzip", "-t", str(p)]).returncode == 0
    d = zlib.decompressobj(31)
    assert d.decompress(out.getvalue()) == ours and d.eof and not d.unused_data


@pytest.mark.parametrize("level", [0, 6])
def test_in_process_backup_round_trip_is_verified_by_gpg_and_in_process(tmp_path, pf, level):
    src = tmp_path / "src"
    files = sample_media()
    write_tree(src, files)
    enc = tmp_path / "m.media.tar.gz.gpg"
    res = MA.write_encrypted_archive(src, enc, None, binding=BINDING, compress_level=level, passphrase_file=pf)
    s = res["summary"]
    assert s["encryption_impl"].startswith("in-process") and oct(enc.stat().st_mode & 0o777) == "0o600"
    r = _gpg_decrypt(enc, pf)
    assert r.returncode == 0 and hashlib.sha256(r.stdout).hexdigest() == s["sha256_plain"]
    assert len(r.stdout) == s["bytes_plain"]
    for mode in ("auto", "gpg"):
        work = tmp_path / f"work-{mode}"
        work.mkdir(mode=0o700)
        v = MA.verify_encrypted(enc, s, pg_backup._gpg_decrypt_cmd(enc, pf), binding=BINDING, passphrase_file=pf,
                                decrypt=mode, keep_as=work / "kept", work_root=work)
        assert v["state"] == "verified" and v["sha256_verified"] == len(files)
        assert v["decryption"] == ("gpg" if mode == "gpg" else "in-process OpenPGP (MDC verified)")
        assert hashlib.sha256((work / "kept").read_bytes()).hexdigest() == s["sha256_plain"]
        out = MA.restore_archive(work / "kept", tmp_path / f"restored-{mode}", s, binding=BINDING)
        assert out["sha256_verified"] == len(files) and tree_digest(tmp_path / f"restored-{mode}") == tree_digest(src)


def test_a_tampered_in_process_artifact_is_refused_and_no_clear_text_is_kept(tmp_path, pf):
    src = tmp_path / "src"
    write_tree(src, {"images/a.jpg": os.urandom(2 * MA.CHUNK)})
    enc = tmp_path / "m.gpg"
    s = MA.write_encrypted_archive(src, enc, None, binding=BINDING, passphrase_file=pf)["summary"]
    raw = bytearray(enc.read_bytes())
    raw[len(raw) // 2] ^= 0x40
    enc.write_bytes(bytes(raw))
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    with pytest.raises(MA.MediaError):
        MA.verify_encrypted(enc, s, pg_backup._gpg_decrypt_cmd(enc, pf), binding=BINDING, passphrase_file=pf,
                            keep_as=work / "kept", work_root=work)
    assert os.listdir(work) == []


def test_a_failed_backup_leaves_no_artifact(tmp_path, pf):
    src = tmp_path / "src"
    write_tree(src, {"images/a.jpg": b"a"})
    os.symlink("/etc/passwd", src / "images" / "link")
    enc = tmp_path / "m.gpg"
    with pytest.raises(MA.UnsupportedSource):
        MA.write_encrypted_archive(src, enc, None, binding=BINDING, passphrase_file=pf)
    assert not enc.exists()


def test_inflation_is_bounded_against_a_decompression_bomb(tmp_path):
    """1 GiB of zeros gzip-9 compressed (≈1 MiB): verifying it must stay within a small, bounded RSS."""
    bomb = tmp_path / "bomb.tar.gz"
    with gzip.open(bomb, "wb", compresslevel=9) as g:
        z = b"\0" * (1 << 20)
        for _ in range(1024):
            g.write(z)
    meta = {"sha256_plain": hashlib.sha256(bomb.read_bytes()).hexdigest(), "bytes_plain": bomb.stat().st_size}
    code = textwrap.dedent(f"""
        import json, os, resource
        from PE.ops.backup import media_archive as MA
        fd = os.open({str(bomb)!r}, os.O_RDONLY)
        try:
            MA.verify_stream(lambda n: os.read(fd, n), {json.dumps(meta)}, binding={{}})
            print("ACCEPTED")
        except MA.MediaError as e:
            print("REFUSED", type(e).__name__)
        print("MAXRSS_KB", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    """)
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=600)
    assert "REFUSED" in r.stdout, r.stdout + r.stderr
    assert int(r.stdout.split("MAXRSS_KB")[1]) < 200 * 1024             # ≪ 1 GiB: never buffered


def test_gzip_level_zero_is_framed_without_zlib_and_level_six_uses_it(tmp_path):
    for level in (0, 6):
        buf = io.BytesIO()
        w = MA._GzipWriter(buf.write, level)
        data = os.urandom(200_000) + b"A" * 300_000
        for i in range(0, len(data), 77_777):
            w.write(data[i:i + 77_777])
        w.close()
        assert gzip.decompress(buf.getvalue()) == data
        if level == 0:
            assert len(buf.getvalue()) > len(data)                   # stored: no compression
        else:
            assert len(buf.getvalue()) < len(data)
