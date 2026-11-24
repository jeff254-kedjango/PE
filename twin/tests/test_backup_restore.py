"""I. isolated backup and recovery of the twin database with the existing PE tooling (ops/backup):
pg_backup as the read-only twin_backup role (encrypted, verified set), then pg_restore_drill into a
SEPARATE throwaway cluster — provision, restore, privilege audit, row counts, and the twin's
runtime readiness + lineage checks (ops/backup/app_check.py `twin`)."""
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
from sqlalchemy.pool import NullPool

from PE.ops.backup import pg_restore_drill

from .conftest import Cluster, pg_bin
from .helpers import insert_observations, points, simulated_provenance


@pytest.fixture(scope="module")
def target_cluster(cluster):
    c = Cluster().start()                                      # a second, isolated cluster
    yield c
    c.stop()


@pytest.fixture(scope="module")
def passphrase(tmp_path_factory):
    p = tmp_path_factory.mktemp("secret") / "passphrase"
    p.write_text(secrets.token_urlsafe(32))
    p.chmod(0o600)
    return p


def _backup(url: str, dest: Path, passphrase: Path | None):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("BACKUP_", "PG"))}
    e.update({"PG_BIN": str(pg_bin()), "BACKUP_DATABASE_URL": url})
    if passphrase:
        e["BACKUP_PASSPHRASE_FILE"] = str(passphrase)
    return subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "twin", "--dest", str(dest)],
                          env=e, capture_output=True, text=True, timeout=600)


@pytest.fixture
def populated(twin, insar_fixtures):
    from PE.twin import publish_insar as PUB
    eng = twin.worker()
    PUB.publish(eng, Path(insar_fixtures["synthetic_dir"]), expect_origin="simulated", activate_it=True)
    with eng.begin() as c:
        insert_observations(c, simulated_provenance(c, label="backup"), points(500))
    eng.dispose()
    return twin


def test_backup_is_taken_by_the_read_only_role_and_restores_completely(populated, target_cluster, passphrase,
                                                                         tmp_path):
    dest = tmp_path / "backups"
    r = _backup(populated.url("twin_backup"), dest, passphrase)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    status = json.loads((dest / "latest.json").read_text())
    assert status["status"] == "ok" and status["local"] == "ok"
    manifest = dest / status["manifest"]
    m = json.loads(manifest.read_text())
    assert m["service"] == "twin" and m["decrypt_verified"] and m["archive_verified"]
    raw = (dest / status["file"]).read_bytes()
    assert b"twin_schema_migrations" not in raw                # encrypted: nothing readable

    target = "drill_" + uuid.uuid4().hex[:8]
    report = pg_restore_drill.drill(manifest, "twin", target, target_cluster.url(), str(passphrase))
    assert report["ok"] is True, json.dumps(report, indent=2, default=str)
    ph = report["phases"]
    assert list(ph) == ["artifacts", "provision", "restore", "model", "data", "app"]
    assert ph["model"]["audit_findings"] == 0
    assert ph["app"]["ready_status"] == 200 and set(ph["app"]["integrity"].values()) == {0}
    assert report["full_recovery"] is True
    print("DRILL " + json.dumps({"rto_seconds": report["rto_seconds"], "phases": {k: v["seconds"] for k, v in ph.items()}}))

    def snapshot(url):
        eng = create_engine(url, poolclass=NullPool)
        with eng.connect() as c:
            out = {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar()
                   for t in ("dataset_generation", "provenance", "observation", "simulation_run", "publication_event",
                             "active_publication", "twin_schema_migrations")}
            out["obs_md5"] = c.execute(text("SELECT md5(string_agg(source_record_key || value::text || ST_AsText(geom), ','"
                                            " ORDER BY provenance_uid, source_record_key)) FROM observation")).scalar()
            out["instance"] = c.execute(text("SELECT instance_uid::text FROM twin_database_identity")).scalar()
        eng.dispose()
        return out
    assert snapshot(target_cluster.url(target)) == snapshot(populated.url())
    target_cluster.admin(f"DROP DATABASE {target} WITH (FORCE)")


def test_backup_refuses_a_credential_that_could_write(populated, passphrase, tmp_path):
    r = _backup(populated.url("twin_worker"), tmp_path / "b", passphrase)
    assert r.returncode != 0
    assert "twin_worker" in (r.stdout + r.stderr)


def test_drill_refuses_to_restore_onto_the_source_cluster(populated, cluster, passphrase, tmp_path):
    dest = tmp_path / "backups"
    assert _backup(populated.url("twin_backup"), dest, passphrase).returncode == 0
    manifest = dest / json.loads((dest / "latest.json").read_text())["manifest"]
    rep = pg_restore_drill.drill(manifest, "twin", "never_" + uuid.uuid4().hex[:6], cluster.url(), str(passphrase))
    assert rep["ok"] is False and "SOURCE cluster" in rep["failed"]
