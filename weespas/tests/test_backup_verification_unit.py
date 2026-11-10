"""Regression tests (no server) for backup-set verification — findings C1 / D1 of
docs/production-readiness/DATABASE_REMEDIATION_REPORT.md §10 (ops/backup/pg_backup.py verify_set).

  C1  complete verification means the decrypted DATABASE archive was listed by a compatible
      pg_restore; checksum-only (no passphrase) is "incomplete", never "verified"; incompatible or
      unavailable tools FAIL; the media archive is checked as a gzip tar and never handed to
      pg_restore; decrypted plaintext lives only in a private 0700 directory / 0600 file and is
      removed on success, failure, timeout and exception;
  D1  manifest artifact names cannot escape the set directory: absolute paths, traversal,
      separators, hidden / empty names and symlinks are refused BEFORE anything is read.

Where a test exercises how verify_set REACTS to pg_restore (its version, exit status, a hang), it uses a
stand-in `pg_restore` script (the `fake_pg_restore` fixture) so the behaviour is deterministic; the real
pg_restore against real and malformed archives is tests/postgres/test_backup_verification.py.
"""
from __future__ import annotations

import io
import json
import os
import secrets
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

from PE.ops.backup import pg_backup as B

# The import root that provides THIS checkout as `PE` (unresolved: PE may be a symlink to it).
ROOT = Path(B.__file__).parents[3]
STEM = "weespas-20260101T000000Z"


@pytest.fixture
def pf(tmp_path):
    p = tmp_path / "pass"
    p.write_text(secrets.token_urlsafe(24))
    p.chmod(0o600)
    return p


@pytest.fixture
def fake_pg_restore(tmp_path, monkeypatch):
    """A stand-in pg_restore: `--version` → FAKE_PG_MAJOR; `--list FILE` succeeds (one TOC entry) iff
    FILE starts with PGDMP, sleeps FAKE_PG_SLEEP first, and logs FILE, its mode and its directory's
    mode to FAKE_PG_LOG — so a test can see exactly what was handed to pg_restore, and how protected."""
    d = tmp_path / "fakebin"
    d.mkdir()
    log = tmp_path / "pg_restore.log"
    script = d / "pg_restore"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "pg_restore (PostgreSQL) ${FAKE_PG_MAJOR:-14}.3"; exit 0; fi\n'
        'f="$2"; sleep "${FAKE_PG_SLEEP:-0}"\n'
        'echo "$f $(stat -c %a "$f") $(stat -c %a "$(dirname "$f")")" >> "$FAKE_PG_LOG"\n'
        'if [ "$(head -c 5 "$f")" = "PGDMP" ]; then printf ";\\n; Archive created\\n1; 0 0 TABLE public t pe\\n"; exit 0; fi\n'
        'echo "pg_restore: error: input file does not appear to be a valid archive" >&2; exit 1\n')
    script.chmod(0o755)
    monkeypatch.setenv("PG_BIN", str(d))
    monkeypatch.setenv("FAKE_PG_LOG", str(log))
    monkeypatch.delenv("FAKE_PG_MAJOR", raising=False)
    monkeypatch.delenv("FAKE_PG_SLEEP", raising=False)
    return {"bin": d, "log": log, "tool": str(script)}


def _media_tar(n: int = 2) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for i in range(n):
            data = f"synthetic media {i}".encode()
            ti = tarfile.TarInfo(f"avatars/{i}.jpg")
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def make_set(d: Path, pf: Path, *, dump: bytes = b"PGDMP\x01\x0esynthetic", media: bytes | None = None,
             media_files: int | None = None, **manifest_extra) -> Path:
    d.mkdir(parents=True, exist_ok=True)

    def enc(plain: bytes, name: str) -> dict:
        clear = d / f".{name}.plain"
        clear.write_bytes(plain)
        out = d / name
        B.encrypt(clear, out, str(pf))
        info = {"file": name, "sha256": B.sha256(out), "sha256_plain": B.sha256(clear), "bytes": out.stat().st_size}
        clear.unlink()
        return info
    m = {**enc(dump, f"{STEM}.dump.gpg"), "pg_dump_major": 14, "server_major": 14, "manifest_version": 2}
    if media is not None:
        m["media"] = {**enc(media, f"{STEM}.media.tar.gz.gpg"), "files": media_files if media_files is not None else 2}
    m.update(manifest_extra)
    path = d / f"{STEM}.manifest.json"
    path.write_text(json.dumps(m))
    return path


def _edit(man: Path, **changes) -> dict:
    m = json.loads(man.read_text())
    for k, v in changes.items():
        if k.startswith("media_"):
            m["media"][k[len("media_"):]] = v
        else:
            m[k] = v
    man.write_text(json.dumps(m))
    return m


# ---- complete verification ----------------------------------------------------------------------

def _media_v2(d: Path, pf: Path, man: Path) -> None:
    """Replace the set's media artifact by a current-format one (with its authenticated inventory),
    bound to this set — what pg_backup --media writes since the media-recovery change."""
    from .media_fixture import build_archive
    m = json.loads(man.read_text())
    m["set_id"] = STEM
    binding = {"set_id": STEM, "service": None, "database_sha256_plain": m["sha256_plain"]}
    clear = d / ".media.plain"
    meta = build_archive(clear, {"avatars/0.jpg": b"synthetic media 0", "avatars/1.jpg": b"synthetic media 1"},
                         binding=binding)
    out = d / f"{STEM}.media.tar.gz.gpg"
    out.unlink(missing_ok=True)
    B.encrypt(clear, out, str(pf))
    clear.unlink()
    m["media"] = {"file": out.name, **meta, "sha256": B.sha256(out), "bytes": out.stat().st_size}
    man.write_text(json.dumps(m))


def test_a_complete_set_is_verified_and_only_the_dump_reaches_pg_restore(tmp_path, pf, fake_pg_restore):
    man = make_set(tmp_path / "set", pf, media=_media_tar(2))
    _media_v2(tmp_path / "set", pf, man)
    work = tmp_path / "work"
    work.mkdir()
    v = B.verify_set(man, str(pf), work_root=work)
    assert v["state"] == "verified" and v["complete"] and v["ok"] and v["not_verified"] == [], v
    assert v["toc_entries"] == 1 and v["media_files"] == 2 and v["pg_restore"] == {"major": 14, "pg_dump_major": 14}
    assert len(v["checks"]) == 5
    calls = fake_pg_restore["log"].read_text().splitlines()
    assert len(calls) == 1                                   # exactly one --list: the database dump
    path, fmode, dmode = calls[0].split()
    assert Path(path).parent.parent == work and Path(path).name == "plain"
    assert (fmode, dmode) == ("600", "700")                  # private file in a private directory
    assert "media" not in path
    assert list(work.iterdir()) == []                        # removed after success


def test_the_media_archive_is_checked_as_a_gzip_tar(tmp_path, pf, fake_pg_restore):
    man = make_set(tmp_path / "a", pf, media=b"checksums match, but this is not a tar.gz")
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any("not a readable gzip tar archive" in e for e in v["errors"]), v
    man = make_set(tmp_path / "b", pf, media=_media_tar(2), media_files=3)
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any("holds 2 file(s), the manifest records 3" in e for e in v["errors"])
    for line in fake_pg_restore["log"].read_text().splitlines():
        assert "media" not in line


def test_a_malformed_database_archive_fails_although_its_checksums_match(tmp_path, pf, fake_pg_restore):
    man = make_set(tmp_path / "s", pf, dump=b"not an archive at all")
    work = tmp_path / "w"
    work.mkdir()
    v = B.verify_set(man, str(pf), work_root=work)
    assert v["state"] == "failed" and not v["complete"]
    assert any("encrypted SHA-256 matches" in c for c in v["checks"])
    assert any("decrypts to the recorded clear-text SHA-256" in c for c in v["checks"])
    assert any("pg_restore cannot read the database archive" in e for e in v["errors"]), v
    assert list(work.iterdir()) == []                        # removed after the failure


def test_a_corrupted_ciphertext_and_a_wrong_passphrase_fail(tmp_path, pf, fake_pg_restore):
    man = make_set(tmp_path / "s", pf)
    enc = man.parent / f"{STEM}.dump.gpg"
    data = bytearray(enc.read_bytes())
    data[len(data) // 2] ^= 0x01
    enc.write_bytes(bytes(data))
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any("SHA-256 does not match" in e for e in v["errors"])
    _edit(man, sha256=B.sha256(enc))                         # even with a "matching" recorded checksum…
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any("gpg failed to decrypt" in e for e in v["errors"]), v   # …it fails
    man2 = make_set(tmp_path / "t", pf)
    other = tmp_path / "other"
    other.write_text("a different passphrase")
    other.chmod(0o600)
    v = B.verify_set(man2, str(other))
    assert v["state"] == "failed" and any("wrong passphrase or damaged file" in e for e in v["errors"])
    assert fake_pg_restore["log"].exists() is False          # pg_restore was never reached


def test_a_missing_artifact_or_wrong_size_fails(tmp_path, pf, fake_pg_restore):
    man = make_set(tmp_path / "s", pf)
    m = _edit(man, bytes=json.loads(man.read_text())["bytes"] + 1)
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any(f"!= manifest {m['bytes']}" in e for e in v["errors"])
    (man.parent / f"{STEM}.dump.gpg").unlink()
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any("missing" in e for e in v["errors"])


def test_incompatible_or_unavailable_pg_restore_is_a_failure(tmp_path, pf, fake_pg_restore, monkeypatch):
    man = make_set(tmp_path / "s", pf)
    monkeypatch.setenv("FAKE_PG_MAJOR", "13")
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any("pg_restore 13 cannot read an archive written by pg_dump 14" in e
                                          for e in v["errors"]), v
    monkeypatch.setenv("PG_BIN", str(tmp_path / "no-such-bin"))
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any("unavailable" in e for e in v["errors"]), v
    v = B.verify_set(man, str(pf), pg_restore=str(tmp_path / "nothing-here"))
    assert v["state"] == "failed" and not v["complete"]


def test_without_a_passphrase_verification_is_incomplete_never_verified(tmp_path, pf, fake_pg_restore):
    man = make_set(tmp_path / "s", pf, media=_media_tar())
    v = B.verify_set(man)
    assert v["state"] == "incomplete" and v["ok"] and not v["complete"]
    assert any("no passphrase" in n for n in v["not_verified"]) and len(v["checks"]) == 2
    # a manifest without the pg_dump version: decrypted and checksummed, but not "verified" either
    _edit(man, pg_dump_major=None)
    v = B.verify_set(man, str(pf))
    assert v["state"] == "incomplete" and any("records no pg_dump version" in n for n in v["not_verified"])
    assert not fake_pg_restore["log"].exists()


def test_the_cli_exit_status_distinguishes_verified_incomplete_and_failed(tmp_path, pf, fake_pg_restore):
    man = make_set(tmp_path / "s", pf)
    env = {k: v for k, v in os.environ.items() if k != "BACKUP_PASSPHRASE_FILE"}
    env["PYTHONPATH"] = str(ROOT)

    def cli(**extra):
        r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--verify-manifest", str(man)],
                           env={**env, **extra}, capture_output=True, text=True, timeout=120)
        return r.returncode, json.loads(r.stdout)
    rc, out = cli(BACKUP_PASSPHRASE_FILE=str(pf))
    assert (rc, out["state"], out["complete"]) == (0, "verified", True)
    rc, out = cli()
    assert (rc, out["state"], out["decryption_checked"]) == (3, "incomplete", False)
    _edit(man, sha256="0" * 64)
    rc, out = cli(BACKUP_PASSPHRASE_FILE=str(pf))
    assert (rc, out["state"]) == (1, "failed")
    pf.chmod(0o644)                                          # an unsafe passphrase file: failed, not a traceback
    rc, out = cli(BACKUP_PASSPHRASE_FILE=str(pf))
    assert (rc, out["state"]) == (1, "failed") and "group / others" in out["errors"][0]


# ---- temporary plaintext: removed on every path -------------------------------------------------

def test_plaintext_is_removed_after_a_pg_restore_timeout(tmp_path, pf, fake_pg_restore, monkeypatch):
    man = make_set(tmp_path / "s", pf)
    work = tmp_path / "w"
    work.mkdir()
    monkeypatch.setenv("FAKE_PG_SLEEP", "30")
    t0 = time.monotonic()
    v = B.verify_set(man, str(pf), work_root=work, timeout=1)
    waited = time.monotonic() - t0
    assert v["state"] == "failed" and any("timed out" in e for e in v["errors"]), v
    assert list(work.iterdir()) == []
    # bounded: the stand-in's `sleep` grandchild holds the pipes open; its whole process group is killed
    assert waited < 15, waited


def test_plaintext_is_removed_after_a_decryption_timeout(tmp_path, pf, fake_pg_restore, monkeypatch):
    man = make_set(tmp_path / "s", pf)
    work = tmp_path / "w"
    work.mkdir()
    # `sh -c "sleep 30; true"`: sh forks sleep, which inherits (and holds open) the stderr pipe
    monkeypatch.setattr(B, "_gpg_decrypt_cmd", lambda src, passphrase_file: ["sh", "-c", "sleep 30; true"])
    t0 = time.monotonic()
    v = B.verify_set(man, str(pf), work_root=work, timeout=1)
    waited = time.monotonic() - t0
    assert v["state"] == "failed" and any("timed out after 1s" in e for e in v["errors"]), v
    assert list(work.iterdir()) == []
    assert waited < 15, waited                               # the timeout BOUNDS the wait (it used to be 30 s)


@pytest.mark.parametrize("exc", [ValueError("induced"), KeyboardInterrupt()])
def test_plaintext_is_removed_after_an_unexpected_exception(tmp_path, pf, fake_pg_restore, monkeypatch, exc):
    man = make_set(tmp_path / "s", pf)
    work = tmp_path / "w"
    work.mkdir()
    seen = []

    def boom(dump, tool, timeout):
        seen.append(dump.exists())
        raise exc
    monkeypatch.setattr(B, "archive_toc_entries", boom)
    with pytest.raises(type(exc)):
        B.verify_set(man, str(pf), work_root=work)
    assert seen == [True] and list(work.iterdir()) == []     # it existed during the check, not after


def test_keep_dump_as_only_after_complete_verification(tmp_path, pf, fake_pg_restore):
    keep = tmp_path / "keep.dump"
    v = B.verify_set(make_set(tmp_path / "bad", pf, dump=b"garbage"), str(pf), keep_dump_as=keep)
    assert v["state"] == "failed" and not keep.exists()
    v = B.verify_set(make_set(tmp_path / "good", pf), str(pf), keep_dump_as=keep)
    assert v["complete"] and keep.read_bytes().startswith(b"PGDMP")


# ---- D1: artifact paths -------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["../outside.dump.gpg", "/etc/passwd", "/tmp/x.dump.gpg", "sub/x.dump.gpg",
                                  "..", ".", "", ".hidden.dump.gpg", "a/../b.dump.gpg", "x.dump.gpg/",
                                  "weespas.media.tar.gz.gpg", "x..dump.gpg", "x\\y.dump.gpg", 42, None])
def test_unsafe_database_artifact_names_are_refused_before_anything_is_read(tmp_path, pf, monkeypatch, name):
    man = make_set(tmp_path / "set", pf)
    _edit(man, file=name)
    read = []
    real = B.sha256
    monkeypatch.setattr(B, "sha256", lambda p: read.append(Path(p)) or real(p))
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any("malformed manifest" in e for e in v["errors"]), (name, v)
    assert read == []                                        # nothing at all was opened


@pytest.mark.parametrize("name", ["../m.media.tar.gz.gpg", "/etc/shadow", "d/m.media.tar.gz.gpg", ""])
def test_unsafe_media_artifact_names_are_refused(tmp_path, pf, name):
    man = make_set(tmp_path / "set", pf, media=_media_tar())
    _edit(man, media_file=name)
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any("media artifact" in e for e in v["errors"]), v


@pytest.mark.parametrize("kind", ["database", "media"])
def test_symlinked_artifacts_are_refused_not_followed(tmp_path, pf, monkeypatch, kind):
    """The symlink points at a byte-identical copy OUTSIDE the set (so every checksum would match if it
    were followed): it is refused and the outside file is never read."""
    man = make_set(tmp_path / "set", pf, media=_media_tar())
    m = json.loads(man.read_text())
    name = m["file"] if kind == "database" else m["media"]["file"]
    art = man.parent / name
    outside = tmp_path / "elsewhere" / name
    outside.parent.mkdir()
    outside.write_bytes(art.read_bytes())
    art.unlink()
    art.symlink_to(outside)
    read = []
    real = B.sha256
    monkeypatch.setattr(B, "sha256", lambda p: read.append(Path(p).resolve()) or real(p))
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any("symbolic link (not followed)" in e for e in v["errors"]), v
    assert outside.resolve() not in read


def test_a_directory_in_place_of_an_artifact_is_refused(tmp_path, pf):
    man = make_set(tmp_path / "set", pf)
    art = man.parent / f"{STEM}.dump.gpg"
    art.unlink()
    art.mkdir()
    v = B.verify_set(man, str(pf))
    assert v["state"] == "failed" and any("is not a regular file" in e for e in v["errors"])


def test_ordinary_artifact_names_are_accepted(tmp_path):
    (tmp_path / "commerce-20261109T120000Z.dump.gpg").write_bytes(b"x")
    (tmp_path / "weespas-20261109T120000Z.media.tar.gz.gpg").write_bytes(b"y")
    assert B.safe_artifact(tmp_path, "commerce-20261109T120000Z.dump.gpg").name.endswith(".dump.gpg")
    assert B.safe_artifact(tmp_path, "weespas-20261109T120000Z.media.tar.gz.gpg").is_file()
    with pytest.raises(B.UnsafeArtifact, match="missing"):
        B.safe_artifact(tmp_path, "weespas-20261109T130000Z.dump.gpg")


def test_manifest_structure_is_validated_before_use():
    good = {"file": f"{STEM}.dump.gpg", "sha256": "a" * 64, "sha256_plain": "b" * 64, "bytes": 10,
            "pg_dump_major": 14, "server_major": 14,
            "media": {"file": f"{STEM}.media.tar.gz.gpg", "sha256": "c" * 64, "sha256_plain": "d" * 64, "files": 2}}
    assert B.manifest_errors(good) == []
    bad_cases = {
        "not an object": [],
        "sha": {**good, "sha256": "XYZ"},
        "bool size": {**good, "bytes": True},
        "negative size": {**good, "bytes": -1},
        "no size": {k: v for k, v in good.items() if k != "bytes"},
        "version": {**good, "pg_dump_major": "14"},
        "version range": {**good, "server_major": 400},
        "media type": {**good, "media": "yes"},
        "media files": {**good, "media": {**good["media"], "files": -3}},
        "same file": {**good, "media": {**good["media"], "file": good["file"]}},
        "db suffix": {**good, "file": f"{STEM}.media.tar.gz.gpg", "media": None},
        "media suffix": {**good, "media": {**good["media"], "file": f"{STEM}.dump.gpg"}},
    }
    for label, m in bad_cases.items():
        assert B.manifest_errors(m), label


def test_retention_does_not_count_a_set_whose_manifest_escapes_its_directory(tmp_path, pf):
    dest = tmp_path / "dest"
    man = make_set(dest, pf)
    assert [s for s, _ in B._valid_sets(dest, "weespas")] == [STEM]
    outside = tmp_path / "x.dump.gpg"
    outside.write_bytes((dest / f"{STEM}.dump.gpg").read_bytes())
    (dest / f"{STEM}.dump.gpg").unlink()
    _edit(man, file="../x.dump.gpg")
    assert B._valid_sets(dest, "weespas") == []
    _edit(man, file=f"{STEM}.dump.gpg")
    (dest / f"{STEM}.dump.gpg").symlink_to(outside)
    assert B._valid_sets(dest, "weespas") == []


def test_a_legacy_media_archive_is_incomplete_never_verified(tmp_path, pf, fake_pg_restore):
    """A media archive without the authenticated inventory (written before format 2) is checked as an
    archive only: the set is INCOMPLETE (code legacy-media), never reported as per-file verified."""
    man = make_set(tmp_path / "set", pf, media=_media_tar(2))
    v = B.verify_set(man, str(pf), work_root=tmp_path)
    assert v["state"] == "incomplete" and not v["complete"] and v["ok"]
    assert v["not_verified_codes"] == ["legacy-media"] and v["media"]["state"] == "archive-only"
