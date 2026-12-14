"""Backup-set verification against REAL archives and the REAL pg_restore (finding C1 of
docs/production-readiness/DATABASE_REMEDIATION_REPORT.md §10; ops/backup/pg_backup.py verify_set).

The backup is taken by the production tool (pg_backup, as the backup role) from a provisioned,
installed, seeded database on a disposable cluster. Proven here:

  * a real set is "verified": both checksums, decryption, the media tar, and `pg_restore --list` of
    the decrypted dump by the cluster's own pg_restore — the TOC count equals the one recorded at dump
    time — and the backup run itself now records that complete verification in the manifest;
  * a wrapper around the real pg_restore shows it is handed exactly one file, the decrypted DATABASE
    dump (private 0700 dir, 0600 file), never the media archive; the plaintext is gone afterwards;
  * archives that real pg_restore cannot read — a truncated real dump, arbitrary bytes — FAIL even with
    matching encrypted and clear-text checksums; the restore drill refuses them in its artifacts phase
    and never creates its target database; a malformed (path-traversing) manifest is refused by the
    drill before it touches the target cluster;
  * a newer pg_restore (the installed PostgreSQL 18 client) can LIST a PostgreSQL 14 archive — which
    is why listing is reported as readability only: the drill still refuses that tool for a 14 target.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from PE.ops.backup import pg_backup as B
from PE.ops.backup import pg_restore_drill

from .conftest import PgCluster, _pg_bin
from .test_migration_upgrade import _import_root
from .test_privilege_separation import _drop, _new_separated, _seed

PG18_RESTORE = Path("/usr/lib/postgresql/18/bin/pg_restore")


@pytest.fixture(scope="module")
def source(pg_cluster):
    sep = _new_separated(pg_cluster)
    sep.seed = _seed(sep)
    yield sep
    _drop(pg_cluster, sep)


@pytest.fixture(scope="module")
def target_cluster():
    c = PgCluster()
    c.start()
    yield c
    c.stop()


@pytest.fixture(scope="module")
def backup(source, tmp_path_factory):
    base = tmp_path_factory.mktemp("bv")
    pf = base / "passphrase"
    pf.write_text(secrets.token_urlsafe(32))
    pf.chmod(0o600)
    media = base / "uploads"
    (media / "avatars").mkdir(parents=True)
    for i in range(3):
        (media / "avatars" / f"{i}.jpg").write_bytes(f"synthetic-{i}".encode())
    dest = base / "dest"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BACKUP_", "PG"))}
    env.update({"PYTHONPATH": _import_root(), "PG_BIN": str(_pg_bin()),
                "BACKUP_DATABASE_URL": source.url(source.model.backup), "BACKUP_PASSPHRASE_FILE": str(pf)})
    r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas", "--dest", str(dest),
                        "--media", str(media)], env=env, capture_output=True, text=True, timeout=600)
    st = json.loads((dest / "latest.json").read_text())
    assert r.returncode == 0 and st["status"] == "ok", (st, r.stderr[-2000:])
    return {"dest": dest, "manifest": dest / st["manifest"], "pf": pf, "base": base}


def _clone_set(backup, tmp_path: Path, dump_plain: bytes | None = None) -> Path:
    """A copy of the real set; optionally with the database dump replaced by `dump_plain`, re-encrypted
    and with BOTH checksums and the size updated — so only the archive itself is wrong."""
    m = json.loads(backup["manifest"].read_text())
    d = tmp_path / "set"
    d.mkdir()
    for name in (m["file"], m["media"]["file"]):
        (d / name).write_bytes((backup["dest"] / name).read_bytes())
    if dump_plain is not None:
        clear = tmp_path / "replacement.plain"
        clear.write_bytes(dump_plain)
        (d / m["file"]).unlink()
        B.encrypt(clear, d / m["file"], str(backup["pf"]))
        m.update(sha256=B.sha256(d / m["file"]), sha256_plain=B.sha256(clear), bytes=(d / m["file"]).stat().st_size)
        m.pop("toc_entries", None)
        clear.unlink()
    man = d / backup["manifest"].name
    man.write_text(json.dumps(m))
    return man


def _real_dump_bytes(backup) -> bytes:
    m = json.loads(backup["manifest"].read_text())
    with B.private_decrypt(backup["dest"] / m["file"], str(backup["pf"])) as (plain, _sha, _n):
        return plain.read_bytes()


def test_a_real_backup_set_is_completely_verified(backup, tmp_path):
    m = json.loads(backup["manifest"].read_text())
    assert m["decrypt_verified"] is True and m["archive_verified"] is True      # recorded by the run itself
    assert m["verified_with_pg_restore_major"] == m["pg_dump_major"]
    work = tmp_path / "work"
    work.mkdir()
    v = B.verify_set(backup["manifest"], str(backup["pf"]), work_root=work)
    assert v["state"] == "verified" and v["complete"], v
    assert v["toc_entries"] == m["toc_entries"] > 30 and v["media_files"] == 3
    assert v["pg_restore"]["major"] == B.tool_major(str(_pg_bin() / "pg_restore"))
    assert list(work.iterdir()) == []
    # the CLI, as an operator runs it
    env = {**os.environ, "PYTHONPATH": _import_root(), "BACKUP_PASSPHRASE_FILE": str(backup["pf"])}
    r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--verify-manifest", str(backup["manifest"])],
                       env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and json.loads(r.stdout)["state"] == "verified"
    env.pop("BACKUP_PASSPHRASE_FILE")
    r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--verify-manifest", str(backup["manifest"])],
                       env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 3 and json.loads(r.stdout)["state"] == "incomplete"


def test_only_the_decrypted_dump_reaches_the_real_pg_restore(backup, tmp_path, monkeypatch):
    wrap = tmp_path / "bin"
    wrap.mkdir()
    log = tmp_path / "calls"
    real = _pg_bin() / "pg_restore"
    (wrap / "pg_restore").write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = "--list" ]; then echo "$2 $(stat -c %a "$2") $(stat -c %a "$(dirname "$2")")" >> {log}; fi\n'
        f'exec {real} "$@"\n')
    (wrap / "pg_restore").chmod(0o755)
    monkeypatch.setenv("PG_BIN", str(wrap))
    work = tmp_path / "work"
    work.mkdir()
    v = B.verify_set(backup["manifest"], str(backup["pf"]), work_root=work)
    assert v["state"] == "verified", v
    calls = log.read_text().splitlines()
    assert len(calls) == 1, calls
    path, fmode, dmode = calls[0].split()
    assert Path(path).parent.parent == work and (fmode, dmode) == ("600", "700") and "media" not in path
    assert not Path(path).exists() and list(work.iterdir()) == []


@pytest.mark.parametrize("variant", ["truncated-real-dump", "arbitrary-bytes", "empty"])
def test_an_archive_real_pg_restore_cannot_read_fails_despite_matching_checksums(backup, tmp_path, variant):
    real = _real_dump_bytes(backup)
    plain = {"truncated-real-dump": real[:64], "arbitrary-bytes": secrets.token_bytes(4096), "empty": b""}[variant]
    man = _clone_set(backup, tmp_path, plain)
    work = tmp_path / "work"
    work.mkdir()
    v = B.verify_set(man, str(backup["pf"]), work_root=work)
    assert v["state"] == "failed" and not v["complete"], v
    assert any("encrypted SHA-256 matches" in c for c in v["checks"])
    assert any("decrypts to the recorded clear-text SHA-256" in c for c in v["checks"])
    assert any("pg_restore cannot read the database archive" in e for e in v["errors"]), v
    assert list(work.iterdir()) == []


def test_the_drill_refuses_an_invalid_archive_before_creating_its_target(source, backup, target_cluster, tmp_path):
    man = _clone_set(backup, tmp_path, _real_dump_bytes(backup)[:64])
    tdb = "drill_" + uuid.uuid4().hex[:8]

    def cluster_state():
        eng = create_engine(target_cluster.url(), isolation_level="AUTOCOMMIT")
        with eng.connect() as c:
            dbs = {r[0] for r in c.execute(text("SELECT datname FROM pg_database"))}
            roles = {r[0] for r in c.execute(text("SELECT rolname FROM pg_roles"))}
        eng.dispose()
        return dbs, roles
    # Roles are cluster-wide and the cluster is shared by this module's tests (a successful drill
    # provisions them), so "nothing was created" is asserted as "the cluster is unchanged".
    before = cluster_state()
    rep = pg_restore_drill.drill(man, "weespas", tdb, target_cluster.url(), str(backup["pf"]),
                                 prefix=source.model.owner[: -len("weespas_owner")])
    assert rep["ok"] is False and rep["failed"] == "artifacts", rep
    assert "pg_restore cannot read the database archive" in rep["phases"]["artifacts"]["error"]
    assert list(rep["phases"]) == ["artifacts"]               # provision (CREATE DATABASE) never ran
    after = cluster_state()
    assert tdb not in after[0]
    assert after == before                                    # no database and no role was created


def test_the_drill_refuses_a_malformed_manifest_before_touching_the_target(backup, tmp_path):
    man = _clone_set(backup, tmp_path)
    m = json.loads(man.read_text())
    m["file"] = "../../etc/passwd"
    man.write_text(json.dumps(m))
    # an unreachable admin URL: the refusal must come before any connection is attempted
    rep = pg_restore_drill.drill(man, "weespas", "drill_x", "postgresql+psycopg2://nobody@127.0.0.1:1/postgres",
                                 str(backup["pf"]))
    assert rep["ok"] is False and rep["failed"].startswith("malformed manifest") and rep["phases"] == {}


def test_a_valid_set_still_restores_through_the_drill(source, backup, target_cluster, store, monkeypatch):
    """The drill consumes verify_set's verified plaintext (keep_dump_as): a good set restores fully —
    and its private work directory (decrypted dump; the restored app's uploads/ in the app phase) is
    removed entirely afterwards (it used to be left behind whenever the app phase wrote into it)."""
    import tempfile as _tf
    made = []
    real_mkdtemp = _tf.mkdtemp

    def recording_mkdtemp(*a, **kw):
        d = real_mkdtemp(*a, **kw)
        made.append(Path(d))
        return d
    monkeypatch.setattr(pg_restore_drill.tempfile, "mkdtemp", recording_mkdtemp)
    tdb = "drill_" + uuid.uuid4().hex[:8]
    from .conftest import assertion_env                      # M7: the restored API's document-assertion key
    app_env = {"PYTHONPATH": _import_root(), "APP_ENV": "production", "SECRET_KEY": secrets.token_urlsafe(48),
               "REDIS_URL": store.url(), "LEGACY_STORE_FENCE_ON_STARTUP": "false", "COOKIE_SECURE": "false",
               **assertion_env()}
    rep = pg_restore_drill.drill(backup["manifest"], "weespas", tdb, target_cluster.url(), str(backup["pf"]),
                                 prefix=source.model.owner[: -len("weespas_owner")], app_env=app_env, keep=False)
    assert rep["ok"] is True, json.dumps(rep, indent=2)
    assert rep["phases"]["artifacts"]["toc_entries"] == json.loads(backup["manifest"].read_text())["toc_entries"]
    assert list(rep["phases"]) == ["artifacts", "provision", "restore", "model", "data", "app"]
    drill_dirs = [d for d in made if d.name.startswith("pe-drill-")]
    assert len(drill_dirs) == 1 and not drill_dirs[0].exists(), drill_dirs


def test_listing_is_readability_not_restorability(source, backup, target_cluster, monkeypatch, tmp_path):
    """A NEWER pg_restore reads an older archive (complete verification passes with it) — but the drill
    still refuses it for an older target server, before creating anything. Uses the installed PG 18
    client when present; otherwise a wrapper reporting a newer major around the real pg_restore."""
    m = json.loads(backup["manifest"].read_text())
    if PG18_RESTORE.is_file() and m["server_major"] < 18:
        newer, newer_major = str(PG18_RESTORE), 18
    else:
        newer_major = m["server_major"] + 1
        d = tmp_path / "newer"
        d.mkdir()
        (d / "pg_restore").write_text(
            f'#!/bin/sh\nif [ "$1" = "--version" ]; then echo "pg_restore (PostgreSQL) {newer_major}.0"; exit 0; fi\n'
            f'exec {_pg_bin() / "pg_restore"} "$@"\n')
        (d / "pg_restore").chmod(0o755)
        newer = str(d / "pg_restore")
    v = B.verify_set(backup["manifest"], str(backup["pf"]), pg_restore=newer)
    assert v["state"] == "verified" and v["pg_restore"]["major"] == newer_major, v
    monkeypatch.setenv("PG_BIN", str(Path(newer).parent))
    tdb = "drill_" + uuid.uuid4().hex[:8]
    rep = pg_restore_drill.drill(backup["manifest"], "weespas", tdb, target_cluster.url(), str(backup["pf"]),
                                 prefix=source.model.owner[: -len("weespas_owner")])
    assert rep["ok"] is False and f"pg_restore {newer_major} is newer than the target server" in rep["failed"]
    assert rep["phases"] == {}
