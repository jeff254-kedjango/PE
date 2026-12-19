"""Backup, restoration and point-in-time recovery on real PostgreSQL (ops/backup/, ops/README.md).

  * a backup taken AS the backup role (explicit SELECT on this database only — no pg_read_all_data:
    tests/postgres/test_backup_credential.py) of a provisioned, installed, seeded
    Weespas database is encrypted (no clear-text row survives in it), checksummed, described by a
    manifest whose row counts and recovery point come from the dump's own snapshot, and reported in
    the status file the monitoring probe reads;
  * the restore drill into a SEPARATE throwaway cluster passes every phase — artifacts, provision,
    restore, privilege audit, row counts + revision, and the application itself started as in
    production on the restored database as weespas_app (/health/ready 200, integrity checks clean) —
    and data written after the recovery point is absent (RPO = the snapshot, measured);
  * the drill refuses: an existing target database, the source cluster itself, a tampered
    ciphertext, a wrong passphrase; a backup without a passphrase is refused and reported as failed;
  * point-in-time recovery: a base backup plus archived WAL replays to a chosen instant on a fresh
    cluster — rows committed before it present, the "mistake" after it absent.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from PE.ops.backup import pg_restore_drill
from PE.ops.monitoring import probe

from .conftest import PgCluster, _free_port, _pg_bin
from .test_migration_upgrade import _import_root
from .test_privilege_separation import _drop, _new_separated, _seed


@pytest.fixture(scope="module")
def source(pg_cluster):
    sep = _new_separated(pg_cluster)
    sep.seed = _seed(sep)
    yield sep
    _drop(pg_cluster, sep)


@pytest.fixture(scope="module")
def target_cluster():
    """The isolated restore environment: its own cluster (own system identifier, own roles)."""
    c = PgCluster()
    c.start()
    yield c
    c.stop()


@pytest.fixture(scope="module")
def passphrase(tmp_path_factory):
    p = tmp_path_factory.mktemp("secret") / "passphrase"
    p.write_text(secrets.token_urlsafe(32))
    p.chmod(0o600)
    return p


def _backup(sep, dest: Path, passphrase: Path | None, **env) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if not k.startswith(("BACKUP_", "PG"))}
    e.update({"PYTHONPATH": _import_root(), "PG_BIN": str(_pg_bin()),
              "BACKUP_DATABASE_URL": sep.url(sep.model.backup), **env})
    if passphrase:
        e["BACKUP_PASSPHRASE_FILE"] = str(passphrase)
    return subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas",
                           "--dest", str(dest)], env=e, capture_output=True, text=True, timeout=600)


@pytest.fixture(scope="module")
def backup(source, passphrase, tmp_path_factory):
    dest = tmp_path_factory.mktemp("backups")
    before = time.time()
    r = _backup(source, dest, passphrase)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    # Written AFTER the backup: must not come back (it is past the recovery point).
    eng = create_engine(source.url(source.app))
    with eng.begin() as c:
        c.execute(text("INSERT INTO contact_submissions (id, inquiry_purpose, description, full_name, message) "
                       "VALUES ('late-row', 'general', 'after the backup', 'late', 'after')"))
    eng.dispose()
    status = json.loads((dest / "latest.json").read_text())
    return {"dest": dest, "status": status, "before": before,
            "manifest": dest / status["manifest"], "file": dest / status["file"]}


def test_the_backup_is_encrypted_checksummed_and_snapshot_consistent(source, backup):
    st, m = backup["status"], json.loads(backup["manifest"].read_text())
    assert st["status"] == "ok" and st["offsite"] == "not configured"
    assert backup["before"] <= st["recovery_point_epoch"] <= st["finished_at"]
    assert m["backup_role"] == source.model.backup and m["alembic_revision"] == "f4a5b6c7d8e9"
    assert m["row_counts"]["users"] >= 1 and m["row_counts"]["payment_ledger"] >= 1
    raw = backup["file"].read_bytes()
    assert raw[:1] in (b"\x8c", b"\xc3")                     # an OpenPGP symmetric-key packet
    for clear in (source.seed["email"].encode(), b"payment_ledger", b"PGDMP"):
        assert clear not in raw                               # nothing readable without the passphrase
    assert not list(backup["dest"].glob(".*partial"))        # no clear-text dump left behind
    assert oct(backup["dest"].stat().st_mode & 0o777) == "0o700"
    # The monitoring probe reads this status file.
    cfg = {**probe.DEFAULTS, "webhooks": [], "checks": [
        {"name": "weespas-backup", "kind": "backup_status", "path": str(backup["dest"] / "latest.json"),
         "max_age_s": 3600}]}
    assert probe.run_cycle(cfg, {}, emit=lambda *_: None) is True


def test_the_backup_role_can_read_everything_and_change_nothing(source):
    eng = create_engine(source.url(source.model.backup))
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM payment_ledger")).scalar() >= 1
    for stmt in ("INSERT INTO contact_submissions (id, inquiry_purpose, description, message) "
                 "VALUES ('b', 'g', 'd', 'm')",
                 "UPDATE users SET name = name", "DELETE FROM favorites"):
        with pytest.raises(DBAPIError) as exc:
            with eng.begin() as c:
                c.execute(text(stmt))
        assert exc.value.orig.pgcode == "42501"
    eng.dispose()


def _app_env(store) -> dict:
    # M7: the restored API signs its document assertions; verify mode refuses to start without its key.
    from .conftest import assertion_env
    return {"PYTHONPATH": _import_root(), "APP_ENV": "production", "SECRET_KEY": secrets.token_urlsafe(48),
            "REDIS_URL": store.url(), "LEGACY_STORE_FENCE_ON_STARTUP": "false", "COOKIE_SECURE": "false",
            **assertion_env()}


def test_a_full_restore_drill_into_an_isolated_cluster(source, backup, target_cluster, passphrase, store):
    prefix = source.model.owner[: -len("weespas_owner")]
    target = "drill_" + uuid.uuid4().hex[:8]
    report = pg_restore_drill.drill(backup["manifest"], "weespas", target, target_cluster.url(), str(passphrase),
                                    prefix=prefix, app_env=_app_env(store))
    assert report["ok"] is True, json.dumps(report, indent=2)
    ph = report["phases"]
    assert list(ph) == ["artifacts", "provision", "restore", "model", "data", "app"]
    assert ph["model"]["audit_findings"] == 0 and ph["app"]["ready_status"] == 200
    assert set(ph["app"]["integrity"].values()) == {0}
    assert ph["data"]["alembic_revision"] == "f4a5b6c7d8e9"
    assert report["rto_seconds"] < 4 * 3600                   # the proposed RTO; measured value in the report
    print("DRILL " + json.dumps({"rto_seconds": report["rto_seconds"],
                                 "phases": {k: v["seconds"] for k, v in ph.items()}}))
    eng = create_engine(target_cluster.url(target))
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM contact_submissions WHERE id = 'late-row'")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM users WHERE id = :u"), {"u": source.seed["uid"]}).scalar() == 1
        # the guards came back, in force, under the owner role
        assert c.execute(text("""SELECT count(*) FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
                                 WHERE NOT t.tgisinternal AND t.tgenabled = 'O'
                                   AND pg_get_userbyid(p.proowner) = :o"""),
                         {"o": source.model.owner}).scalar() == len(source.model.guards) == 10   # 6 + 3 (c1d2e3f4a5b6) + 1 (d2e3f4a5b6c7)
    eng.dispose()
    rt = create_engine(target_cluster.url(target).replace("pgtest@", f"{source.app}@"))
    with pytest.raises(DBAPIError) as exc:
        with rt.begin() as c:
            c.execute(text("ALTER TABLE payment_ledger DISABLE TRIGGER trg_payment_ledger_no_update"))
    assert exc.value.orig.pgcode == "42501"
    rt.dispose()
    target_cluster.admin(f"DROP DATABASE {target} WITH (FORCE)")


def test_the_drill_refuses_to_overwrite_or_to_restore_onto_the_source(source, backup, target_cluster, passphrase,
                                                                     pg_cluster):
    prefix = source.model.owner[: -len("weespas_owner")]
    existing = "exists_" + uuid.uuid4().hex[:8]
    target_cluster.admin(f"CREATE DATABASE {existing}")
    r = pg_restore_drill.drill(backup["manifest"], "weespas", existing, target_cluster.url(), str(passphrase),
                               prefix=prefix)
    assert r["ok"] is False and "already exists" in r["failed"] and r["phases"] == {}
    target_cluster.admin(f"DROP DATABASE {existing}")
    r = pg_restore_drill.drill(backup["manifest"], "weespas", "never_" + uuid.uuid4().hex[:6], pg_cluster.url(),
                               str(passphrase), prefix=prefix)
    assert r["ok"] is False and "SOURCE cluster" in r["failed"] and r["phases"] == {}


def test_a_tampered_or_undecryptable_backup_is_refused_before_anything_is_restored(
        source, backup, target_cluster, passphrase, tmp_path):
    prefix = source.model.owner[: -len("weespas_owner")]
    copy = tmp_path / "b"
    copy.mkdir()
    for f in (backup["file"], backup["manifest"]):
        shutil.copy(f, copy / f.name)
    blob = bytearray((copy / backup["file"].name).read_bytes())
    blob[len(blob) // 2] ^= 0x01
    (copy / backup["file"].name).write_bytes(bytes(blob))
    target = "tamper_" + uuid.uuid4().hex[:6]
    r = pg_restore_drill.drill(copy / backup["manifest"].name, "weespas", target, target_cluster.url(),
                               str(passphrase), prefix=prefix)
    assert r["ok"] is False and "checksum does not match" in r["phases"]["artifacts"]["error"]
    wrong = tmp_path / "wrong"
    wrong.write_text("not-the-passphrase")
    wrong.chmod(0o600)
    r = pg_restore_drill.drill(backup["manifest"], "weespas", target, target_cluster.url(), str(wrong),
                               prefix=prefix)
    assert r["ok"] is False and "gpg failed" in r["phases"]["artifacts"]["error"]
    with create_engine(target_cluster.url()).connect() as c:
        assert c.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": target}).scalar() is None


def test_a_backup_without_a_passphrase_or_database_is_refused_and_reported(source, tmp_path):
    r = _backup(source, tmp_path / "np", None)
    st = json.loads((tmp_path / "np" / "latest.json").read_text())
    assert r.returncode == 1 and st["status"] == "failed" and "refusing to write an unencrypted backup" in st["error"]
    assert not list((tmp_path / "np").glob("*.dump*")) and not list((tmp_path / "np").glob(".*"))
    pf = tmp_path / "pf"
    pf.write_text("x" * 32)
    pf.chmod(0o644)
    r = _backup(source, tmp_path / "loose", pf)
    assert r.returncode == 1 and "readable by group" in json.loads((tmp_path / "loose" / "latest.json").read_text())["error"]
    pf.chmod(0o600)
    r = _backup(source, tmp_path / "down", pf,
                BACKUP_DATABASE_URL=f"postgresql://{source.model.backup}@127.0.0.1:{_free_port()}/nope")
    st = json.loads((tmp_path / "down" / "latest.json").read_text())
    assert r.returncode == 1 and st["status"] == "failed" and "OperationalError" in st["error"]
    assert "password" not in st["error"].lower()


# ---- point-in-time recovery ---------------------------------------------------------------------

def _pg(bin_dir: Path, *args, **kw):
    return subprocess.run([str(bin_dir / args[0]), *map(str, args[1:])], check=True, capture_output=True,
                          text=True, timeout=300, **kw)


def test_point_in_time_recovery_replays_archived_wal_to_a_chosen_instant():
    """The mechanism a PITR deployment relies on (continuous WAL archiving + a base backup), on
    PostgreSQL 14 itself. Archive storage here is a local directory; in production it must be
    off-host (ops/README.md: BLOCKED on hosting)."""
    pgbin = _pg_bin()
    root = Path(tempfile.mkdtemp(prefix="wpitr"))
    archive, data, base, restored = root / "archive", root / "data", root / "base", root / "restored"
    archive.mkdir()
    port, port2 = _free_port(), _free_port()
    opts = (f"-p {port} -c listen_addresses=127.0.0.1 -k {root} -c wal_level=replica -c archive_mode=on "
            f"-c archive_command='cp %p {archive}/%f' -c archive_timeout=0")
    try:
        _pg(pgbin, "initdb", "-D", data, "-U", "pgtest", "--auth=trust", "-E", "UTF8", "--locale=C")
        _pg(pgbin, "pg_ctl", "-D", data, "-w", "-l", root / "log", "-o", opts, "start")
        url = f"postgresql+psycopg2://pgtest@127.0.0.1:{port}/postgres"
        eng = create_engine(url, isolation_level="AUTOCOMMIT")
        with eng.connect() as c:
            c.execute(text("CREATE TABLE ledger (id serial PRIMARY KEY, note text NOT NULL, at timestamptz DEFAULT now())"))
        _pg(pgbin, "pg_basebackup", "-h", "127.0.0.1", "-p", port, "-U", "pgtest", "-D", base, "-X", "stream", "-c", "fast")
        with eng.connect() as c:
            for i in range(50):
                c.execute(text("INSERT INTO ledger (note) VALUES (:n)"), {"n": f"good-{i}"})
            time.sleep(1.1)
            target = c.execute(text("SELECT now()")).scalar()
            time.sleep(1.1)
            c.execute(text("DELETE FROM ledger"))                                   # the mistake
            c.execute(text("INSERT INTO ledger (note) VALUES ('after-the-mistake')"))
            seg = c.execute(text("SELECT pg_walfile_name(pg_current_wal_lsn())")).scalar()
            c.execute(text("SELECT pg_switch_wal()"))
            for _ in range(100):
                if (archive / seg).exists():
                    break
                time.sleep(0.1)
            assert (archive / seg).exists(), "the WAL segment holding the mistake was not archived"
        eng.dispose()
        _pg(pgbin, "pg_ctl", "-D", data, "-m", "immediate", "stop")                 # the primary is lost

        t0 = time.monotonic()
        shutil.copytree(base, restored)
        (restored / "recovery.signal").write_text("")
        with (restored / "postgresql.auto.conf").open("a") as f:
            f.write(f"restore_command = 'cp {archive}/%f %p'\n"
                    f"recovery_target_time = '{target.isoformat()}'\nrecovery_target_action = 'promote'\n")
        os.chmod(restored, 0o700)
        _pg(pgbin, "pg_ctl", "-D", restored, "-w", "-l", root / "log2", "-o",
            f"-p {port2} -c listen_addresses=127.0.0.1 -k {root}", "start")
        eng = create_engine(f"postgresql+psycopg2://pgtest@127.0.0.1:{port2}/postgres")
        with eng.connect() as c:
            for _ in range(200):
                if c.execute(text("SELECT NOT pg_is_in_recovery()")).scalar():
                    break
                time.sleep(0.1)
                c.rollback()
            assert c.execute(text("SELECT NOT pg_is_in_recovery()")).scalar()
            notes = [r[0] for r in c.execute(text("SELECT note FROM ledger ORDER BY id"))]
        eng.dispose()
        recovery_s = time.monotonic() - t0
        assert notes == [f"good-{i}" for i in range(50)], notes[:5]
        print(f"PITR recovered to {target.isoformat()} in {recovery_s:.2f}s")
    finally:
        for d in (data, restored):
            subprocess.run([str(pgbin / "pg_ctl"), "-D", str(d), "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(root, ignore_errors=True)
