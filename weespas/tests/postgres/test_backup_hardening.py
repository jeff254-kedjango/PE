"""Backup and recovery hardening on real PostgreSQL (work package E of
docs/production-readiness/DATABASE_REMEDIATION_REPORT.md; ops/backup/).

Complements test_backup_restore.py / test_backup_credential.py (credential self-check, snapshot
consistency, encryption, full drill, tamper / wrong-passphrase / existing-target / source-cluster
refusals) with the failure modes those did not cover:

  * client / server major-version compatibility is CHECKED and recorded: an unsupported restore
    combination (pg_restore newer than the target server — the PostgreSQL 18 tools against a 14
    server, as in this environment) is refused before any database is created;
  * the manifest describes the recovery point and every artifact, and verify_set re-checks them
    independently (encrypted SHA-256, decrypted SHA-256), including the media archive;
  * an off-host transfer failure makes the run FAILED (the local set is kept and valid); a working
    one copies byte-identical files; --require-offsite fails an unconfigured run;
  * a failure after the dump (encryption) leaves no clear text and no unverified artifact;
  * a failing run never prunes; pruning keeps the newest valid set even beside incomplete ones;
  * the drill refuses a non-identifier target name and records its outcome for the preflight.
"""
from __future__ import annotations

import json
import os
import secrets
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from PE.ops.backup import pg_backup, pg_restore_drill

from .conftest import PgCluster, _pg_bin
from .test_migration_upgrade import _import_root
from .test_privilege_separation import _drop, _new_separated, _seed

PG18_BIN = Path("/usr/lib/postgresql/18/bin")


@pytest.fixture(scope="module")
def source(pg_cluster):
    sep = _new_separated(pg_cluster)
    sep.seed = _seed(sep)
    yield sep
    _drop(pg_cluster, sep)


@pytest.fixture
def passphrase(tmp_path):
    p = tmp_path / "secret" / "passphrase"
    p.parent.mkdir()
    p.write_text(secrets.token_urlsafe(32))
    p.chmod(0o600)
    return p


def _backup(sep, dest: Path, passphrase: Path, *extra_args: str, path_prefix: str | None = None, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("BACKUP_", "PG"))}
    e.update({"PYTHONPATH": _import_root(), "PG_BIN": str(_pg_bin()),
              "BACKUP_DATABASE_URL": sep.url(sep.model.backup), "BACKUP_PASSPHRASE_FILE": str(passphrase), **env})
    if path_prefix:
        e["PATH"] = path_prefix + os.pathsep + e.get("PATH", "")
    r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas", "--dest", str(dest),
                        *extra_args], env=e, capture_output=True, text=True, timeout=600)
    st = json.loads((dest / "latest.json").read_text())
    return r, st


def test_the_manifest_records_versions_and_every_artifact_verifies(source, passphrase, tmp_path):
    media = tmp_path / "media"
    (media / "avatars").mkdir(parents=True)
    (media / "avatars" / "a.jpg").write_bytes(b"synthetic-image-bytes")
    dest = tmp_path / "bk"
    r, st = _backup(source, dest, passphrase, "--media", str(media))
    assert r.returncode == 0 and st["status"] == "ok" and st["local"] == "ok", (st, r.stderr[-2000:])
    m = json.loads((dest / st["manifest"]).read_text())
    assert m["manifest_version"] == 2 and m["decrypt_verified"] is True
    assert m["server_major"] >= 14 and m["server_version_num"] // 10000 == m["server_major"]
    assert m["pg_dump_major"] >= m["server_major"]
    assert m["alembic_revision"] == "a0b1c2d3e4f5" and m["recovery_point"] and m["toc_entries"] > 30
    assert m["media"]["files"] == 1 and (dest / m["media"]["file"]).is_file()
    # Independent re-verification of the set, with and without the passphrase.
    v = pg_backup.verify_set(dest / st["manifest"], str(passphrase))
    assert v["ok"] and len(v["checks"]) == 5, v
    # since C1: complete = the decrypted dump was LISTED by a compatible pg_restore, the media checked as a tar
    assert v["state"] == "verified" and v["complete"] and v["toc_entries"] == m["toc_entries"] and v["media_files"] == 1
    # The CLI form, as an operator runs it on any set.
    e = {**os.environ, "PYTHONPATH": _import_root(), "BACKUP_PASSPHRASE_FILE": str(passphrase)}
    rv = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--verify-manifest",
                         str(dest / st["manifest"])], env=e, capture_output=True, text=True)
    assert rv.returncode == 0 and json.loads(rv.stdout)["decryption_checked"] is True
    # Tampering with the MEDIA archive (not covered by the database checksum) is detected.
    mf = dest / m["media"]["file"]
    data = bytearray(mf.read_bytes())
    data[-5] ^= 0xFF
    mf.write_bytes(bytes(data))
    v = pg_backup.verify_set(dest / st["manifest"], str(passphrase))
    assert not v["ok"] and any("SHA-256 does not match" in x for x in v["errors"])
    rv = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--verify-manifest",
                         str(dest / st["manifest"])], env=e, capture_output=True, text=True)
    assert rv.returncode == 1
    # No clear text anywhere in the destination.
    assert not list(dest.glob(".*partial"))
    for f in dest.glob("*.gpg"):
        assert b"PGDMP" not in f.read_bytes() and source.seed["email"].encode() not in f.read_bytes()


def test_an_offsite_failure_is_a_failed_backup_and_success_copies_identical_files(source, passphrase, tmp_path):
    dest = tmp_path / "bk"
    r, st = _backup(source, dest, passphrase, BACKUP_OFFSITE_CMD="false {file}")
    assert r.returncode == 1 and st["status"] == "failed"
    assert st["local"] == "ok" and st["offsite"].startswith("failed") and "only on this host" in st["error"]
    assert st["pruned"] == []
    assert pg_backup.verify_set(dest / st["manifest"], str(passphrase))["ok"]   # the local set is kept, valid
    # The monitoring probe alerts on it.
    from PE.ops.monitoring import probe
    ok, detail = probe.check_backup_status({"path": str(dest / "latest.json"), "max_age_s": 3600}, time.time())
    assert ok is False and "failed" in detail

    remote = tmp_path / "remote"
    remote.mkdir()
    r, st = _backup(source, dest, passphrase, BACKUP_OFFSITE_CMD=f"cp {{file}} {remote}/")
    assert r.returncode == 0 and st["status"] == "ok" and st["offsite"] == "ok", st
    for name in (st["file"], st["manifest"]):
        assert (remote / name).read_bytes() == (dest / name).read_bytes()

    r, st = _backup(source, tmp_path / "bk2", passphrase, "--require-offsite")
    assert r.returncode == 1 and st["status"] == "failed" and st["offsite"] == "not configured"
    assert st["local"] == "ok" and "--require-offsite" in st["error"]


def test_a_failure_after_the_dump_leaves_no_clear_text_or_unverified_artifact(source, passphrase, tmp_path):
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "gpg").write_text("#!/bin/sh\necho 'gpg: simulated failure' >&2\nexit 2\n")
    (fake / "gpg").chmod(0o755)
    dest = tmp_path / "bk"
    r, st = _backup(source, dest, passphrase, path_prefix=str(fake))
    assert r.returncode == 1 and st["status"] == "failed" and st["local"] == "failed"
    assert "simulated failure" in st["error"]
    leftovers = [p.name for p in dest.iterdir() if p.name != "latest.json"]
    assert leftovers == [], leftovers                      # no .partial clear-text dump, no .gpg, no manifest


@pytest.mark.parametrize("problem", ["group-readable", "symlink", "empty"])
def test_an_unsafe_passphrase_file_is_refused(source, passphrase, tmp_path, problem):
    pf = passphrase
    if problem == "group-readable":
        pf.chmod(0o640)
    elif problem == "symlink":
        link = tmp_path / "link"
        link.symlink_to(pf)
        pf = link
    else:
        pf.write_text("")
    dest = tmp_path / "bk"
    r, st = _backup(source, dest, pf)
    assert r.returncode == 1 and st["status"] == "failed"
    assert not list(dest.glob("*.gpg")) and not list(dest.glob(".*partial"))


def test_a_failing_run_never_prunes_and_the_last_valid_set_survives(source, passphrase, tmp_path):
    dest = tmp_path / "bk"
    r, first = _backup(source, dest, passphrase)
    assert r.returncode == 0
    old = time.time() - 30 * 86400                          # make the valid set look 30 days old
    for f in dest.glob(first["manifest"].replace(".manifest.json", ".*")):
        os.utime(f, (old, old))
    # Two INCOMPLETE newer "sets" (manifest only): they must not count as recovery copies.
    for i in range(2):
        (dest / f"weespas-29991231T00000{i}Z.manifest.json").write_text(json.dumps({"file": "missing.gpg", "bytes": 1}))
    # A failing run (off-host copy fails): nothing is pruned.
    time.sleep(1.1)
    r, st = _backup(source, dest, passphrase, "--keep-days", "1", "--keep-min", "1", BACKUP_OFFSITE_CMD="false {file}")
    assert st["status"] == "failed" and st["pruned"] == []
    assert (dest / first["manifest"]).exists() and (dest / first["file"]).exists()
    # A successful run with keep-min 1: the old valid set may now go (a newer VALID one exists); the
    # incomplete ones are never touched (left for inspection), and the newest valid set stays.
    time.sleep(1.1)
    r, st = _backup(source, dest, passphrase, "--keep-days", "1", "--keep-min", "1")
    assert st["status"] == "ok"
    valid = [s for s, _ in pg_backup._valid_sets(dest, "weespas")]
    assert st["manifest"].replace(".manifest.json", "") in valid and len(valid) >= 1
    assert len(list(dest.glob("weespas-2999*.manifest.json"))) == 2
    r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas", "--dest", str(dest),
                        "--keep-min", "0"], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": _import_root()})
    assert r.returncode == 2 and "at least 1" in r.stderr


def test_an_unsupported_version_combination_is_refused_before_anything_is_restored(source, passphrase, tmp_path,
                                                                                    monkeypatch):
    """This environment's real situation: PostgreSQL 18 client tools beside PostgreSQL 14 servers.
    pg_restore 18 against a 14 target used to fail half-way (`SET transaction_timeout`); it is now
    refused up front, with the reason, and no target database is created. Uses the real PostgreSQL 18
    client tools when they are installed and newer than the test clusters; otherwise a stand-in
    pg_restore that reports a newer major (the refusal happens before pg_restore does anything else)."""
    dest = tmp_path / "bk"
    r, st = _backup(source, dest, passphrase)
    assert r.returncode == 0
    server_major = int(json.loads((dest / st["manifest"]).read_text())["server_major"])
    if (PG18_BIN / "pg_restore").is_file() and server_major < 18:
        newer_bin, newer = PG18_BIN, 18
    else:
        newer = server_major + 1
        newer_bin = tmp_path / "newer-bin"
        newer_bin.mkdir()
        (newer_bin / "pg_restore").write_text(f"#!/bin/sh\necho 'pg_restore (PostgreSQL) {newer}.0'\n")
        (newer_bin / "pg_restore").chmod(0o755)
    target = PgCluster()
    target.start()
    try:
        monkeypatch.setenv("PG_BIN", str(newer_bin))
        tdb = "drill_" + uuid.uuid4().hex[:8]
        report = pg_restore_drill.drill(dest / st["manifest"], "weespas", tdb, target.url(), str(passphrase),
                                        prefix=source.model.owner[: -len("weespas_owner")])
        assert report["ok"] is False
        assert f"pg_restore {newer} is newer than the target server" in report["failed"], report
        assert report["phases"] == {}
        eng = create_engine(target.url(), isolation_level="AUTOCOMMIT")
        with eng.connect() as c:
            assert not c.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": tdb}).scalar()
        eng.dispose()
    finally:
        target.stop()


def test_the_drill_refuses_a_non_identifier_target_and_records_its_outcome(source, passphrase, tmp_path):
    dest = tmp_path / "bk"
    r, st = _backup(source, dest, passphrase)
    rep = pg_restore_drill.drill(dest / st["manifest"], "weespas", 'x"; DROP DATABASE postgres; --',
                                 "postgresql+psycopg2://nobody@127.0.0.1:1/postgres", str(passphrase))
    assert rep["ok"] is False and "plain lower-case identifier" in rep["failed"]
    status = tmp_path / "drill.json"
    pg_restore_drill.write_drill_status(status, rep)
    s = json.loads(status.read_text())
    assert s["ok"] is False and s["finished_at"] > 0 and stat.S_ISREG(status.stat().st_mode)
