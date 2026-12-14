"""Database + uploaded-media disaster recovery on real PostgreSQL (ops/backup/, ops/RUNBOOKS.md).

  * a backup with --media of a provisioned, seeded Weespas database whose rows reference uploaded
    files in every local media domain: the media artifact is encrypted, carries an authenticated
    per-file inventory bound to the set, and the database snapshot's references all resolve into it;
  * THREE consecutive full recovery drills, each into a fresh database and a fresh media directory:
    every phase passes — artifacts, provision, restore, model, data, media, app — the media is the
    exact verified artifact (decrypted once, during preflight), every file matches path / size /
    SHA-256, and the recovered application serves every referenced file from the restored root;
  * refusals BEFORE anything is created (no target database, no roles, no media directory): an
    invalid media artifact with a valid dump, an invalid dump with a valid media artifact, a wrong or
    missing passphrase, an existing destination (left untouched), a destination another drill holds;
  * the backup refuses an inconsistent recovery point (a database reference with no file) and a
    media directory that changes during the run — no manifest is published, nothing is left;
  * the recovered application FAILS its check for a missing referenced file and for a reference
    that escapes the media root;
  * compatibility: database-only backups and drills behave as before (and say they are not a full
    recovery), a legacy media set is never reported as per-file verified.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from PE.ops.backup import media_archive as MA
from PE.ops.backup import pg_backup, pg_restore_drill

from ..media_fixture import sample_media, seed_media_rows, tree_digest, write_tree
from .conftest import PgCluster, _pg_bin
from .test_migration_upgrade import _import_root
from .test_privilege_separation import _drop, _new_separated, _seed

PHASES = ["artifacts", "provision", "restore", "model", "data", "media", "app"]


@pytest.fixture(scope="module")
def source(pg_cluster):
    sep = _new_separated(pg_cluster)
    sep.seed = _seed(sep)
    yield sep
    _drop(pg_cluster, sep)


@pytest.fixture(scope="module")
def media_dir(source, tmp_path_factory):
    root = tmp_path_factory.mktemp("live") / "uploads"
    files = sample_media()
    write_tree(root, files, empty_dirs=["images/empty-album"])
    counts = seed_media_rows(source.url(source.model.migrator), source.model.owner,
                             {p: len(b) for p, b in files.items()}, user_id=source.seed["uid"])
    return {"root": root, "files": files, "counts": counts}


@pytest.fixture(scope="module")
def target_cluster():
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


def _backup(sep, dest: Path, passphrase: Path | None, *extra: str, **env) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if not k.startswith(("BACKUP_", "PG"))}
    e.update({"PYTHONPATH": _import_root(), "PG_BIN": str(_pg_bin()),
              "BACKUP_DATABASE_URL": sep.url(sep.model.backup), **env})
    if passphrase:
        e["BACKUP_PASSPHRASE_FILE"] = str(passphrase)
    return subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas",
                           "--dest", str(dest), *extra], env=e, capture_output=True, text=True, timeout=900)


@pytest.fixture(scope="module")
def backup(source, media_dir, passphrase, tmp_path_factory):
    dest = tmp_path_factory.mktemp("backups")
    r = _backup(source, dest, passphrase, "--media", str(media_dir["root"]))
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    status = json.loads((dest / "latest.json").read_text())
    return {"dest": dest, "status": status, "manifest": dest / status["manifest"], "pf": passphrase}


def _app_env(store) -> dict:
    # M7: the restored API signs its document assertions; verify mode refuses to start without its key.
    from .conftest import assertion_env
    return {"PYTHONPATH": _import_root(), "APP_ENV": "production", "SECRET_KEY": secrets.token_urlsafe(48),
            "REDIS_URL": store.url(), "LEGACY_STORE_FENCE_ON_STARTUP": "false", "COOKIE_SECURE": "false",
            **assertion_env()}


def _prefix(source) -> str:
    return source.model.owner[: -len("weespas_owner")]


def _roles(cluster, like: str) -> list[str]:
    eng = create_engine(cluster.url())
    with eng.connect() as c:
        out = [r[0] for r in c.execute(text("SELECT rolname FROM pg_roles WHERE rolname LIKE :l"), {"l": like})]
    eng.dispose()
    return out


def _db_exists(cluster, name: str) -> bool:
    eng = create_engine(cluster.url())
    with eng.connect() as c:
        out = bool(c.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": name}).scalar())
    eng.dispose()
    return out


# ---- the backup ----------------------------------------------------------------------------------

def test_the_media_artifact_is_encrypted_inventoried_and_consistent_with_the_snapshot(backup, media_dir):
    m = json.loads(backup["manifest"].read_text())
    med = m["media"]
    assert m["set_id"] == backup["manifest"].name[: -len(".manifest.json")]
    assert med["format"] == MA.ARCHIVE_FORMAT and med["verified"] == "verified"
    assert med["files"] == len(media_dir["files"]) and med["content_bytes"] == sum(len(b) for b in media_dir["files"].values())
    assert med["source_change_check"] == "passed" and med["compress_level"] == 0
    rc = med["reference_check"]
    assert rc["state"] == "passed" and rc["missing"] == 0 and rc["path_escapes"] == 0
    assert rc["local_files_referenced"] >= 6 and rc["external"] >= 1
    assert set(rc["by_domain"]) >= {"property_images", "property_videos", "avatars", "category_icons"}
    raw = (backup["dest"] / med["file"]).read_bytes()
    assert raw[:1] in (b"\x8c", b"\xc3")
    for clear in (b"INVENTORY.json", b"avatars/", "ünïcödé".encode()):
        assert clear not in raw
    # nothing hidden or clear-text left beside the set; the manifest was published only once verified
    assert sorted(p.name for p in backup["dest"].iterdir() if p.name.startswith(".")) == []
    v = pg_backup.verify_set(backup["manifest"], str(backup["pf"]))
    assert v["state"] == "verified" and v["media"]["state"] == "verified"
    assert v["media"]["sha256_verified"] == med["files"]
    assert backup["status"]["media_files"] == med["files"]


def test_verification_without_a_passphrase_is_never_complete(backup):
    v = pg_backup.verify_set(backup["manifest"], None)
    assert v["state"] == "incomplete" and not v["complete"] and v["media"]["state"] == "checksum-only"


# ---- three consecutive full recoveries ------------------------------------------------------------

def test_three_consecutive_full_recovery_drills(source, backup, media_dir, target_cluster, store, tmp_path, monkeypatch):
    decrypts: list[str] = []
    real_verify = MA.verify_encrypted

    def counting(enc, *a, **k):
        decrypts.append(enc.name)
        return real_verify(enc, *a, **k)
    monkeypatch.setattr(MA, "verify_encrypted", counting)
    m = json.loads(backup["manifest"].read_text())
    reports = []
    for run in range(3):
        decrypts.clear()
        target = f"drill_{run}_{uuid.uuid4().hex[:6]}"
        dest = tmp_path / f"run{run}" / "uploads"
        dest.parent.mkdir()
        t0 = time.monotonic()
        rep = pg_restore_drill.drill(backup["manifest"], "weespas", target, target_cluster.url(), str(backup["pf"]),
                                     prefix=_prefix(source), app_env=_app_env(store), media_dest=dest,
                                     media_reserve_bytes=0)
        assert rep["ok"] is True and rep["full_recovery"] is True, json.dumps(rep, indent=2)[-6000:]
        assert list(rep["phases"]) == PHASES and rep["recovery_scope"] == "database+media"
        assert decrypts == [m["media"]["file"]]                          # decrypted ONCE, in preflight
        mr = rep["media_restore"]
        assert mr["archive_sha256"] == m["media"]["sha256_plain"] and mr["archive_matches_verified_artifact"]
        assert mr["files"] == mr["expected_files"] == mr["sha256_verified"] == len(media_dir["files"])
        assert mr["bytes"] == mr["expected_bytes"] and (mr["missing"], mr["unexpected"], mr["mismatched"]) == (0, 0, 0)
        refs = rep["media_references"]
        assert refs["ok"] and refs["mount_is_restored_root"] and refs["mount_root"] == os.path.realpath(dest)
        assert refs["missing"] == 0 and refs["path_escapes"] == 0 and refs["resolved"] == refs["local_files_referenced"]
        assert refs["sha256_checked"] == refs["local_files_referenced"] and refs["served_files_checked"] >= 4
        assert refs["missing_file_status"] == 404
        assert rep["phases"]["app"]["ready_status"] == 200 and set(rep["phases"]["app"]["integrity"].values()) == {0}
        assert tree_digest(dest) == tree_digest(media_dir["root"])
        assert stat_mode(dest) == 0o750 and stat_mode(dest / "images" / "0a1b2c.jpg") == 0o640
        reports.append({"run": run, "rto_seconds": rep["rto_seconds"], "wall": round(time.monotonic() - t0, 3),
                        "phases": {k: v["seconds"] for k, v in rep["phases"].items()}})
        if run < 2:
            target_cluster.admin(f"DROP DATABASE {target} WITH (FORCE)")
            shutil.rmtree(dest)
        else:
            pytest.media_kept = {"target": target, "dest": dest}
    print("MEDIA-DRILLS " + json.dumps(reports))


def stat_mode(p: Path) -> int:
    return p.stat().st_mode & 0o777


def _app_check(target_cluster, target: str, source, dest: Path, store, inventory: dict | None = None,
               tmp: Path | None = None) -> dict:
    env = {**os.environ, **_app_env(store), "UPLOAD_DIR": str(dest), "DATABASE_SCHEMA_STARTUP": "verify",
           "DATABASE_URL": target_cluster.url(target).replace("pgtest@", f"{source.model.readwrite[0]}@")}
    argv = [sys.executable, "-m", "PE.ops.backup.app_check", "weespas", "--media-root", str(dest)]
    if inventory is not None:
        inv = tmp / "inv.json"
        inv.write_text(json.dumps(inventory))
        argv += ["--media-inventory", str(inv)]
    r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=600, cwd=str(tmp))
    return json.loads([ln for ln in r.stdout.splitlines() if ln.startswith("{")][-1])


def test_the_recovered_application_fails_for_a_missing_or_escaping_reference(source, target_cluster, store,
                                                                           media_dir, tmp_path):
    kept = getattr(pytest, "media_kept", None)
    if kept is None:
        pytest.fail("the three-drill test did not leave its last recovery for inspection")
    target, dest = kept["target"], kept["dest"]
    inv = {p: [len(b), hashlib.sha256(b).hexdigest()] for p, b in media_dir["files"].items()}
    out = _app_check(target_cluster, target, source, dest, store, inv, tmp_path)
    assert out["ok"] and out["media"]["ok"], out
    victim = dest / "videos" / "vid one.mp4"
    saved = victim.read_bytes()
    victim.unlink()
    out = _app_check(target_cluster, target, source, dest, store, inv, tmp_path)
    assert not out["ok"] and out["media"]["missing"] == 1 and out["media"]["by_domain"]["property_videos"]["missing"] == 1
    victim.write_bytes(saved)
    eng = create_engine(target_cluster.url(target))
    with eng.begin() as c:
        c.execute(text("UPDATE agents SET agent_profile_picture = '/uploads/../../../etc/passwd' WHERE id = "
                       "(SELECT id FROM agents WHERE agent_profile_picture LIKE '/uploads/%' ORDER BY id LIMIT 1)"))
    eng.dispose()
    out = _app_check(target_cluster, target, source, dest, store, inv, tmp_path)
    assert not out["ok"] and out["media"]["path_escapes"] == 1
    target_cluster.admin(f"DROP DATABASE {target} WITH (FORCE)")


# ---- refusals before anything is created ----------------------------------------------------------

def _clone(backup, tmp_path: Path) -> Path:
    m = json.loads(backup["manifest"].read_text())
    d = tmp_path / "set"
    d.mkdir()
    for name in (m["file"], m["media"]["file"], backup["manifest"].name):
        shutil.copy2(backup["dest"] / name, d / name)
    return d / backup["manifest"].name


def _flip(path: Path, at: float = 0.5) -> None:
    b = bytearray(path.read_bytes())
    b[int(len(b) * at)] ^= 0x01
    path.write_bytes(bytes(b))


def _rehash(man: Path, kind: str) -> None:
    """Re-record the ciphertext checksum + size (the attacker controls the manifest too)."""
    m = json.loads(man.read_text())
    entry = m if kind == "database" else m["media"]
    f = man.parent / entry["file"]
    entry["sha256"], entry["bytes"] = pg_backup.sha256(f), f.stat().st_size
    man.write_text(json.dumps(m))


@pytest.mark.parametrize("case", ["media-ciphertext-checksum", "media-ciphertext-tampered", "media-plaintext-sha",
                                  "media-inventory-sha", "media-file-count", "dump-ciphertext-checksum",
                                  "dump-plaintext-sha", "wrong-passphrase", "missing-passphrase"])
def test_an_invalid_artifact_is_refused_before_any_target_is_created(source, backup, target_cluster, tmp_path, case):
    man = _clone(backup, tmp_path)
    m = json.loads(man.read_text())
    pf = str(backup["pf"])
    if case == "media-ciphertext-checksum":
        _flip(man.parent / m["media"]["file"])
    elif case == "media-ciphertext-tampered":
        _flip(man.parent / m["media"]["file"], 0.7)
        _rehash(man, "media")
    elif case == "media-plaintext-sha":
        m["media"]["sha256_plain"] = "0" * 64
        man.write_text(json.dumps(m))
    elif case == "media-inventory-sha":
        m["media"]["inventory_sha256"] = "1" * 64
        man.write_text(json.dumps(m))
    elif case == "media-file-count":
        m["media"]["files"] += 1
        man.write_text(json.dumps(m))
    elif case == "dump-ciphertext-checksum":
        _flip(man.parent / m["file"])
    elif case == "dump-plaintext-sha":
        m["sha256_plain"] = "0" * 64                     # also breaks the inventory binding: both refuse
        man.write_text(json.dumps(m))
    elif case == "wrong-passphrase":
        w = tmp_path / "wrong"
        w.write_text("wrong")
        w.chmod(0o600)
        pf = str(w)
    else:
        pf = ""
    prefix = f"r{uuid.uuid4().hex[:6]}_"
    target = "never_" + uuid.uuid4().hex[:8]
    dest = tmp_path / "recovery" / "uploads"
    dest.parent.mkdir()
    rep = pg_restore_drill.drill(man, "weespas", target, target_cluster.url(), pf, prefix=prefix, media_dest=dest)
    assert rep["ok"] is False and rep["full_recovery"] is False
    assert list(rep["phases"]) == ["artifacts"] and rep["phases"]["artifacts"]["ok"] is False, rep
    assert not _db_exists(target_cluster, target) and _roles(target_cluster, prefix + "%") == []
    assert not dest.exists() and os.listdir(dest.parent) == []


def test_an_existing_destination_is_refused_untouched(backup, target_cluster, tmp_path):
    dest = tmp_path / "uploads"
    dest.mkdir()
    (dest / "sentinel.jpg").write_bytes(b"production upload")
    before = tree_digest(tmp_path)
    target = "never_" + uuid.uuid4().hex[:8]
    rep = pg_restore_drill.drill(backup["manifest"], "weespas", target, target_cluster.url(), str(backup["pf"]),
                                 media_dest=dest)
    assert rep["ok"] is False and "already exists" in rep["failed"] and rep["phases"] == {}
    assert tree_digest(tmp_path) == before and not _db_exists(target_cluster, target)
    empty = tmp_path / "empty"
    empty.mkdir()
    rep = pg_restore_drill.drill(backup["manifest"], "weespas", target, target_cluster.url(), str(backup["pf"]),
                                 media_dest=empty)
    assert rep["ok"] is False and "already exists" in rep["failed"] and os.listdir(empty) == []


def test_a_destination_another_drill_holds_is_refused_before_provisioning(backup, target_cluster, tmp_path):
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    lock = MA.DestLock(fd, "uploads", kind="drill")
    try:
        target = "never_" + uuid.uuid4().hex[:8]
        rep = pg_restore_drill.drill(backup["manifest"], "weespas", target, target_cluster.url(),
                                     str(backup["pf"]), media_dest=tmp_path / "uploads")
    finally:
        lock.release()
        os.close(fd)
    assert rep["ok"] is False and "in progress" in rep["failed"] and rep["phases"] == {}
    assert not _db_exists(target_cluster, target) and not (tmp_path / "uploads").exists()


def test_a_destination_overlapping_the_source_media_is_refused(backup, media_dir, target_cluster):
    inside = media_dir["root"] / "restored-here"
    rep = pg_restore_drill.drill(backup["manifest"], "weespas", "never_x", target_cluster.url(), str(backup["pf"]),
                                 media_dest=inside)
    assert rep["ok"] is False and "overlaps" in rep["failed"] and not inside.exists()


# ---- backup-side consistency ----------------------------------------------------------------------

def test_a_reference_without_its_file_fails_the_backup_and_publishes_nothing(source, media_dir, passphrase, tmp_path):
    partial = tmp_path / "uploads"
    shutil.copytree(media_dir["root"], partial)
    (partial / "images" / "0a1b2c.jpg").unlink()                     # deleted, row not yet: not quiesced
    dest = tmp_path / "backups"
    r = _backup(source, dest, passphrase, "--media", str(partial))
    st = json.loads((dest / "latest.json").read_text())
    assert r.returncode == 1 and st["status"] == "failed" and "not one recovery point" in st["error"]
    assert sorted(p.name for p in dest.iterdir()) == ["latest.json"]    # no manifest, no artifact, no clear text


def test_a_media_change_during_the_backup_fails_it_and_publishes_nothing(source, media_dir, passphrase, tmp_path,
                                                                         monkeypatch):
    live = tmp_path / "uploads"
    shutil.copytree(media_dir["root"], live)
    real = MA.write_encrypted_archive

    def racing(src, dst, cmd, **kw):
        def mutate(rel):
            if rel.startswith("images/"):
                (live / "trade" / "images" / f"new-{uuid.uuid4().hex}.webp").write_bytes(b"uploaded mid-backup")
        return real(src, dst, cmd, **{**kw, "on_file": mutate})
    monkeypatch.setattr(MA, "write_encrypted_archive", racing)
    dest = tmp_path / "backups"
    for k, v in {"BACKUP_DATABASE_URL": source.url(source.model.backup), "BACKUP_PASSPHRASE_FILE": str(passphrase),
                 "PG_BIN": str(_pg_bin())}.items():
        monkeypatch.setenv(k, v)
    rc = pg_backup.main(["--service", "weespas", "--dest", str(dest), "--media", str(live)])
    st = json.loads((dest / "latest.json").read_text())
    assert rc == 1 and st["status"] == "failed" and "SourceChanged" in st["error"]
    assert sorted(p.name for p in dest.iterdir()) == ["latest.json"]


# ---- compatibility ----------------------------------------------------------------------------------

def test_a_database_only_backup_and_drill_are_unchanged_and_not_called_full(source, passphrase, target_cluster, store,
                                                                         tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("media processing in a database-only operation")
    monkeypatch.setattr(pg_backup, "_media_references", boom)
    monkeypatch.setattr(MA, "write_encrypted_archive", boom)
    monkeypatch.setattr(MA, "verify_encrypted", boom)
    monkeypatch.setattr(MA, "restore_archive", boom)
    dest = tmp_path / "backups"
    for k, v in {"BACKUP_DATABASE_URL": source.url(source.model.backup), "BACKUP_PASSPHRASE_FILE": str(passphrase),
                 "PG_BIN": str(_pg_bin())}.items():
        monkeypatch.setenv(k, v)
    assert pg_backup.main(["--service", "weespas", "--dest", str(dest)]) == 0
    st = json.loads((dest / "latest.json").read_text())
    man = dest / st["manifest"]
    assert json.loads(man.read_text())["media"] is None and "media_file" not in st
    for kw, scope in (({}, "database-only"), ({"database_only": True}, "database-only (explicit)")):
        target = "dbonly_" + uuid.uuid4().hex[:8]
        rep = pg_restore_drill.drill(man, "weespas", target, target_cluster.url(), str(passphrase),
                                     prefix=_prefix(source), app_env=_app_env(store), keep=False, **kw)
        assert rep["ok"] is True, json.dumps(rep, indent=2)[-3000:]
        assert list(rep["phases"]) == ["artifacts", "provision", "restore", "model", "data", "app"]
        assert rep["recovery_scope"] == scope and rep["full_recovery"] is False and "NOT recovered" in rep["full_recovery_reason"]
        assert rep["media_artifact"] == {"state": "absent"}
    rep = pg_restore_drill.drill(man, "weespas", "never_y", target_cluster.url(), str(passphrase),
                                 media_dest=tmp_path / "uploads")
    assert rep["ok"] is False and "no media artifact" in rep["failed"] and rep["phases"] == {}


def test_a_legacy_media_set_is_never_called_per_file_verified(source, backup, target_cluster, store, tmp_path):
    """A set written before the inventory (format 1: bare relative names, no INVENTORY.json): verifiable
    only as an archive — INCOMPLETE, refused for a media recovery, usable for a database-only one."""
    man = _clone(backup, tmp_path)
    m = json.loads(man.read_text())
    legacy_src = tmp_path / "legacy-src"
    write_tree(legacy_src, {"images/a.jpg": b"legacy"})
    tar = tmp_path / "legacy.tar.gz"
    n = pg_backup.archive_dir(legacy_src, tar)
    enc = man.parent / m["media"]["file"]
    enc.unlink()
    pg_backup.encrypt(tar, enc, str(backup["pf"]))
    m["media"] = {"file": enc.name, "files": n, "sha256_plain": pg_backup.sha256(tar), "sha256": pg_backup.sha256(enc),
                  "bytes": enc.stat().st_size}
    man.write_text(json.dumps(m))
    v = pg_backup.verify_set(man, str(backup["pf"]))
    assert v["state"] == "incomplete" and v["media"]["state"] == "archive-only" and v["not_verified_codes"] == ["legacy-media"]
    rep = pg_restore_drill.drill(man, "weespas", "never_z", target_cluster.url(), str(backup["pf"]),
                                 media_dest=tmp_path / "uploads")
    assert rep["ok"] is False and "legacy" in rep["failed"] and not (tmp_path / "uploads").exists()
    target = "legacy_" + uuid.uuid4().hex[:8]
    rep = pg_restore_drill.drill(man, "weespas", target, target_cluster.url(), str(backup["pf"]),
                                 prefix=_prefix(source), app_env=_app_env(store), keep=False, database_only=True)
    assert rep["ok"] is True and rep["full_recovery"] is False and rep["media_artifact"]["state"] == "archive-only"
