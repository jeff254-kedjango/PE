"""Restore a backup into an ISOLATED PostgreSQL and prove the result can serve (ops/README.md).

    export RESTORE_ADMIN_URL=postgresql://postgres@restore-host:5432/postgres   # superuser, NOT prod
    export BACKUP_PASSPHRASE_FILE=/run/secrets/pe-backup-passphrase
    python -m PE.ops.backup.pg_restore_drill --manifest /backups/weespas-<ts>.manifest.json \\
        --service weespas --target-db weespas_drill_<date> --media-dest /srv/recovery/<date>/uploads \\
        [--report drill.json]

Scope: with --media-dest the drill restores the database AND the uploaded media of the set (a FULL
recovery); --database-only restores the database alone, explicitly. Without either (the pre-media
invocation) it restores the database only — and reports full_recovery: false for a service whose
complete recovery needs its local media (weespas), so a database-only drill is never mistaken for a
complete application recovery.

Refusals (nothing is touched): the target database name is not a plain identifier, the target
database already exists (a drill never overwrites), the target cluster IS the backup's source cluster
(same system_identifier) unless --allow-same-cluster (for single-host development only), or the
PostgreSQL versions are an unsupported combination — a target older than the source, a pg_restore
that cannot read the archive or is newer than the target server (pg_backup.check_restore_tools).
Then, timed phase by phase:

  artifacts   pg_backup.verify_set, complete: manifest structure, safe artifact paths (no traversal,
              no symlinks), sizes, encrypted + decrypted SHA-256, media archive structure, and
              `pg_restore --list` with the drill's own target-checked pg_restore. Anything short of
              "verified" stops the drill BEFORE the target database is created.
  provision   CREATE DATABASE, then the service's privilege model (ops/db/privileges.py provision):
              the dump's owners and grants name these roles
  restore     pg_restore --single-transaction --exit-on-error (all or nothing)
  model       provision again (database-level ACLs are not in a dump) and audit(): must be clean
  data        every table's row count equals the count taken IN the backup's snapshot; the Alembic
              revision equals the manifest's; every large object has its recorded length and SHA-256
              (and there are no others); no sequence is behind its recorded state
  media       (--media-dest) the media archive retained by `artifacts` — the exact decrypted bytes
              that verified, never decrypted again — extracted into a fresh staging directory beside
              the destination, every file re-read from disk and matched (path, size, SHA-256) with the
              authenticated inventory, nothing missing or unexpected, then published by one no-replace
              rename (media_archive.restore_archive). An existing destination is refused untouched.
  app         the service started as in production against the restored database, as its RUNTIME
              role, with /health/ready 200 and the service's integrity checks clean (app_check.py);
              with media: UPLOAD_DIR = the restored root, the /uploads mount proven to serve from it,
              every database media reference resolved beneath it (size + SHA-256 against the
              inventory), and representative files read back through GET /uploads/…

--status-file PATH writes {ok, finished_at, rto_seconds, recovery_point, backup, failed} for the
deployment preflight (ops/preflight.py --restore-drill-status), which requires a recent passing drill.

RTO of the drill = artifacts start → app check passed. RPO of the backup = the manifest's recovery
point (the snapshot's own timestamp — not the time the job started). Exit 0 only if every phase passed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess  # nosec B404  # runs pg_restore / gpg / the app check with fixed argument vectors
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from PE.ops.backup import media_archive as MA
from PE.ops.backup.pg_backup import (IncompatibleTools, check_restore_tools, libpq_env, manifest_errors, pg_tool,
                                    run, tool_major, verify_set)
from PE.ops.db import privileges as P

# Does a COMPLETE recovery of the service need its local uploaded media? weespas stores uploads under
# UPLOAD_DIR (routers/media.py, routers/me.py); commerce stores none (its media URLs point at weespas);
# the twin spatial core stores none in M2 (evidence files arrive with object storage, M13).
MEDIA_REQUIRED = {"weespas": True, "commerce": False, "twin": False}


class DrillFailed(RuntimeError):
    pass


_DB_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _url_for(admin_url: str, db: str, user: str | None = None, password: str | None = None) -> str:
    u = urllib.parse.urlparse(admin_url.replace("postgresql+psycopg2://", "postgresql://", 1))
    user = user if user is not None else urllib.parse.unquote(u.username or "")
    cred = urllib.parse.quote(user) + (":" + urllib.parse.quote(password) if password else
                                       (":" + u.password if (u.password and user == u.username) else ""))
    return f"postgresql+psycopg2://{cred}@{u.hostname}:{u.port or 5432}/{db}"


def _verify_large_objects(url: str, expected: dict) -> int:
    """Every large object of the backup restored with exactly its bytes (SHA-256), and none extra."""
    import hashlib

    import psycopg2
    env = libpq_env(url)
    conn = psycopg2.connect(host=env["PGHOST"], port=env["PGPORT"], dbname=env["PGDATABASE"],
                            user=env["PGUSER"], password=env.get("PGPASSWORD"))
    try:
        cur = conn.cursor()
        cur.execute("SELECT oid::text FROM pg_largeobject_metadata ORDER BY 1")
        have = [r[0] for r in cur.fetchall()]
        if sorted(have) != sorted(expected):
            raise DrillFailed(f"large objects differ: restored {len(have)}, backup {len(expected)}")
        for oid, want in expected.items():
            h, n = hashlib.sha256(), 0
            lo = conn.lobject(int(oid), "rb")
            while chunk := lo.read(1 << 20):
                h.update(chunk)
                n += len(chunk)
            lo.close()
            if n != want["bytes"] or h.hexdigest() != want["sha256"]:
                raise DrillFailed(f"large object {oid} differs: {n} bytes vs {want['bytes']}")
    finally:
        conn.rollback()
        conn.close()
    return len(expected)


def _verify_sequences(url: str, expected: dict) -> int:
    """Every sequence of the backup exists and is not BEHIND the state recorded in the snapshot (the
    dump reads sequences after the manifest does, so equal or ahead; behind = rows could collide)."""
    eng = create_engine(url, poolclass=NullPool)
    try:
        with eng.connect() as c:
            q = c.dialect.identifier_preparer.quote
            for name, want in expected.items():
                if not c.execute(text("SELECT to_regclass(:n)"), {"n": f"public.{name}"}).scalar():
                    raise DrillFailed(f"sequence {name} missing after restore")
                last, called = c.execute(text("SELECT last_value, is_called FROM public." + q(name))).one()  # nosec B608  # name (a manifest key) is quoted by the dialect's identifier preparer; nothing else is interpolated
                if (int(last), bool(called)) < (want["last_value"], want["is_called"]):
                    raise DrillFailed(f"sequence {name} restored behind the backup: {last}/{called} < "
                                      f"{want['last_value']}/{want['is_called']}")
    finally:
        eng.dispose()
    return len(expected)


def _within(path: str, root: str) -> bool:
    """path is root or beneath it (real paths, compared by components — not a string prefix)."""
    try:
        return os.path.commonpath([os.path.realpath(path), os.path.realpath(root)]) == os.path.realpath(root)
    except ValueError:
        return False


def _media_preflight(manifest: dict, media_dest: Path, work: Path, reserve_bytes: int) -> dict:
    """Everything about the media destination that can be refused BEFORE anything is created."""
    media = manifest.get("media")
    if not media:
        raise DrillFailed("the backup set has no media artifact: a database + media recovery is impossible "
                          "(use --database-only to restore the database alone)")
    if media.get("format") != MA.ARCHIVE_FORMAT:
        raise DrillFailed("the backup set's media archive is a legacy one without an authenticated per-file "
                          "inventory: its files cannot be verified after extraction, so it is not restored "
                          "(--database-only restores the database; take a new backup for a full drill)")
    try:
        MA.prepare_destination(media_dest)
    except MA.DestinationRefused as exc:
        raise DrillFailed(str(exc)) from None
    dest = Path(os.path.abspath(media_dest))
    for label, root in (("the backup's media source directory", media.get("source_dir")),
                        ("UPLOAD_DIR of this process", os.environ.get("UPLOAD_DIR"))):
        if root and (_within(str(dest), root) or _within(root, str(dest))):
            raise DrillFailed(f"the media destination {dest} overlaps {label} ({root}): a drill never restores "
                              "into, over or around live uploads")
    # Storage plan: the retained clear-text archive (work dir) + the extracted tree (destination).
    archive_need = int(media.get("bytes_plain") or 0) + int(manifest.get("bytes_plain") or 0)
    tree_need = int(media["content_bytes"]) + 4096 * (int(media["files"]) + int(media["dirs"]))
    same_fs = os.stat(work).st_dev == os.stat(dest.parent).st_dev
    plan = {"work_dir": str(work), "destination_parent": str(dest.parent), "same_filesystem": same_fs,
            "retained_archive_bytes": archive_need, "restored_tree_bytes": tree_need, "reserve_bytes": reserve_bytes,
            "free_work_bytes": MA.free_bytes(work), "free_destination_bytes": MA.free_bytes(dest.parent)}
    if same_fs:
        if plan["free_work_bytes"] < archive_need + tree_need + reserve_bytes:
            raise DrillFailed(f"not enough free space: {plan['free_work_bytes']} bytes free, "
                              f"{archive_need + tree_need + reserve_bytes} needed (retained archives + restored "
                              f"media + reserve)")
    elif plan["free_work_bytes"] < archive_need + reserve_bytes or plan["free_destination_bytes"] < tree_need + reserve_bytes:
        raise DrillFailed(f"not enough free space for the retained archive ({archive_need}) or the restored media "
                          f"({tree_need}) plus the {reserve_bytes}-byte reserve")
    return plan


def drill(manifest_path: Path, service: str, target_db: str, admin_url: str, passphrase_file: str, *,
          prefix: str = "", allow_same_cluster: bool = False, runtime_password: str | None = None,
          app_env: dict | None = None, keep: bool = True, media_dest: Path | None = None,
          database_only: bool = False, media_dir_mode: int = MA.DEFAULT_DIR_MODE,
          media_file_mode: int = MA.DEFAULT_FILE_MODE, media_reserve_bytes: int = 1 << 30) -> dict:
    model = P.MODELS[service].with_prefix(prefix) if prefix else P.MODELS[service]
    if not _DB_NAME.match(target_db or ""):
        return {"service": service, "target_db": target_db, "ok": False, "full_recovery": False, "phases": {},
                "failed": "the target database name must be a plain lower-case identifier"}
    if media_dest is not None and database_only:
        return {"service": service, "target_db": target_db, "ok": False, "full_recovery": False, "phases": {},
                "failed": "--media-dest and --database-only are mutually exclusive"}
    # The manifest is validated BEFORE any of its values is used (as a path, a checksum or a version).
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, ValueError) as exc:
        return {"service": service, "target_db": target_db, "ok": False, "full_recovery": False, "phases": {},
                "failed": f"manifest unreadable ({type(exc).__name__})"}
    bad = manifest_errors(manifest)
    if bad:
        return {"service": service, "target_db": target_db, "ok": False, "full_recovery": False, "phases": {},
                "failed": "malformed manifest: " + "; ".join(bad)}
    with_media = media_dest is not None
    scope = "database+media" if with_media else ("database-only (explicit)" if database_only else "database-only")
    set_id = manifest.get("set_id") or manifest_path.name[: -len(".manifest.json")]
    report: dict = {"service": service, "target_db": target_db, "backup": manifest["file"], "backup_set": set_id,
                    "recovery_point": manifest.get("recovery_point"), "recovery_scope": scope, "phases": {}}
    if with_media:
        report["media_destination"] = str(Path(os.path.abspath(media_dest)))
    t_start = time.monotonic()

    def phase(name, fn):
        t = time.monotonic()
        try:
            out = fn()
        except Exception as exc:
            report["phases"][name] = {"ok": False, "seconds": round(time.monotonic() - t, 3),
                                      "error": f"{type(exc).__name__}: {str(exc)[:800]}"}
            detail = getattr(exc, "result", None)
            if detail:
                report["phases"][name]["detail"] = {k: v for k, v in detail.items() if not k.startswith("_")}
            raise DrillFailed(name) from exc
        report["phases"][name] = {"ok": True, "seconds": round(time.monotonic() - t, 3), **(out or {})}

    admin = create_engine(_url_for(admin_url, "postgres"), poolclass=NullPool, isolation_level="AUTOCOMMIT")
    work = Path(tempfile.mkdtemp(prefix="pe-drill-"))
    os.chmod(work, 0o700)
    clear = work / "restore.dump"
    retained_media = work / "media.tar.gz"
    inventory_file = work / "media-inventory.json"
    created = False
    published: dict | None = None
    drill_lock = None
    try:
        if with_media:
            try:
                MA.check_modes(media_dir_mode, media_file_mode)
            except ValueError as exc:
                raise DrillFailed(f"media modes: {exc}") from None
            report["storage"] = _media_preflight(manifest, media_dest, work, media_reserve_bytes)
            dest = Path(report["media_destination"])
            pfd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                drill_lock = MA.DestLock(pfd, dest.name, kind="drill")
            except MA.DestinationRefused as exc:
                os.close(pfd)
                raise DrillFailed(str(exc)) from None
            drill_lock.parent_dir_fd = pfd
        with admin.connect() as c:
            if c.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": target_db}).scalar():
                raise DrillFailed(f"target database {target_db} already exists: a drill never overwrites")
            sysid = c.execute(text("SELECT system_identifier::text FROM pg_control_system()")).scalar()
            target_major = int(c.execute(text("SELECT current_setting('server_version_num')::int")).scalar()) // 10000
        if sysid == manifest.get("source_system_identifier") and not allow_same_cluster:
            raise DrillFailed("the target cluster is the backup's SOURCE cluster; restore drills run on an "
                              "isolated cluster (--allow-same-cluster for single-host development only)")
        restore_tool = pg_tool("pg_restore", target_major)
        try:
            restore_major = tool_major(restore_tool)
            check_restore_tools(restore_major, target_major, dump_major=manifest.get("pg_dump_major"),
                                source_major=manifest.get("server_major"))
        except IncompatibleTools as exc:
            raise DrillFailed(str(exc)) from exc
        report["versions"] = {"target_server_major": target_major, "pg_restore_major": restore_major,
                              "source_server_major": manifest.get("server_major"),
                              "pg_dump_major": manifest.get("pg_dump_major")}

        def artifacts():
            # The SAME complete verification as `pg_backup --verify-manifest` (one implementation):
            # safe artifact paths, sizes, both checksums, decryption, `pg_restore --list` — with THIS
            # drill's pg_restore, already checked against the target server above — and the media
            # archive member by member against its authenticated inventory. Only a "verified" set
            # proceeds; the verified clear-text dump AND media archive are kept (in the drill's private
            # work directory) so exactly those bytes are restored. Runs before the target database is
            # created: an invalid database OR media artifact never gets that far.
            v = verify_set(manifest_path, passphrase_file, pg_restore=restore_tool, work_root=work,
                           keep_dump_as=clear, keep_media_as=retained_media if with_media else None)
            report["database_artifact"] = {"state": "failed" if v["errors"] else "verified",
                                           "toc_entries": v.get("toc_entries")}
            report["media_artifact"] = ({k: v["media"].get(k) for k in ("state", "files", "dirs", "content_bytes",
                                                                         "sha256_verified", "archive_bytes",
                                                                         "inventory_sha256")}
                                        if v.get("media") else {"state": "absent"})
            # A database-only drill may restore from a set whose (legacy) media archive could only be
            # checked as an archive — it does not restore that media. Nothing else short of complete.
            tolerated = [] if with_media else ["legacy-media"]
            if v["errors"] or any(c not in tolerated for c in v.get("not_verified_codes", [])) \
                    or (v["not_verified"] and not v.get("not_verified_codes")):
                raise DrillFailed(f"backup set {v['state']}: " + "; ".join(v["errors"] + v["not_verified"]))
            if not clear.is_file():
                raise DrillFailed("the verified database dump was not retained")
            if with_media and (v.get("media", {}).get("state") != "verified" or not retained_media.is_file()):
                raise DrillFailed("the media artifact did not verify completely")
            return {"toc_entries": v["toc_entries"], "checks": len(v["checks"]),
                    "media_state": report["media_artifact"]["state"]}

        def provision():
            nonlocal created
            with admin.connect() as c:
                c.execute(text(f'CREATE DATABASE "{target_db}"'))
            created = True
            eng = create_engine(_url_for(admin_url, target_db), poolclass=NullPool)
            with eng.begin() as c:
                # the roles, not the verifier schema: the dump carries pe_auth with its registered keys; model_check
                # provisions again after the restore, which re-installs and audits it
                P.provision(c, model, log=lambda *_: None, install_verifier=False)
            eng.dispose()

        def restore():
            env = libpq_env(_url_for(admin_url, target_db))
            run([restore_tool, "--single-transaction", "--exit-on-error", "--no-password",
                 "--dbname", env["PGDATABASE"], str(clear)], env=env)

        def model_check():
            eng = create_engine(_url_for(admin_url, target_db), poolclass=NullPool)
            with eng.begin() as c:
                P.provision(c, model, log=lambda *_: None)
                found = P.audit(c, model)
            eng.dispose()
            if found:
                raise DrillFailed("privilege audit: " + "; ".join(found))
            return {"audit_findings": 0}

        def data():
            eng = create_engine(_url_for(admin_url, target_db), poolclass=NullPool)
            diffs = {}
            with eng.connect() as c:
                q = c.dialect.identifier_preparer.quote
                for t, n in manifest["row_counts"].items():
                    # names come from the manifest FILE: quoted as identifiers, never trusted as SQL
                    got = c.execute(text("SELECT count(*) FROM public." + q(t))).scalar()  # nosec B608  # t (a manifest key) is quoted by the dialect's identifier preparer; nothing else is interpolated
                    if got != n:
                        diffs[t] = {"backup": n, "restored": got}
                rev = (c.execute(text("SELECT version_num FROM alembic_version")).scalar()
                       if c.execute(text("SELECT to_regclass('public.alembic_version')")).scalar() else None)
            eng.dispose()
            if diffs or rev != manifest.get("alembic_revision"):
                raise DrillFailed(f"row counts differ: {diffs}; revision {rev} vs {manifest.get('alembic_revision')}")
            los = _verify_large_objects(_url_for(admin_url, target_db), manifest.get("large_objects", {}))
            seqs = _verify_sequences(_url_for(admin_url, target_db), manifest.get("sequences", {}))
            return {"tables": len(manifest["row_counts"]), "rows": sum(manifest["row_counts"].values()),
                    "alembic_revision": rev, "large_objects": los, "sequences": seqs}

        def media():
            nonlocal published
            r = MA.restore_archive(retained_media, Path(report["media_destination"]), manifest["media"],
                                   binding=MA.binding_for(manifest), dir_mode=media_dir_mode,
                                   file_mode=media_file_mode, reserve_bytes=media_reserve_bytes, keep_inventory=True)
            published = r
            inv = r.pop("_inventory")
            fd = os.open(inventory_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(inv, f)
            del inv
            report["media_restore"] = {k: r.get(k) for k in (
                "destination", "expected_files", "files", "expected_bytes", "bytes", "expected_dirs", "dirs",
                "sha256_verified", "missing", "unexpected", "mismatched", "dir_differences",
                "archive_matches_verified_artifact", "archive_sha256", "atomic_publish", "file_mode", "dir_mode")}
            return {k: r.get(k) for k in ("files", "bytes", "sha256_verified", "missing", "unexpected", "mismatched",
                                          "extract_and_hash_seconds", "tree_check_seconds", "sync_seconds")}

        def app():
            env = {**os.environ, **(app_env or {}),
                   "DATABASE_URL": _url_for(admin_url, target_db, model.readwrite[0], runtime_password),
                   # the integrity checks read EVERY row (row-level security hides rows from the runtime role
                   # without a principal); app_check runs them in a READ ONLY transaction on the RESTORED database
                   "PE_INTEGRITY_DATABASE_URL": _url_for(admin_url, target_db),
                   "DATABASE_SCHEMA_STARTUP": "verify", "PYTHONDONTWRITEBYTECODE": "1"}
            env.pop("AUTHORITY_DATABASE_URL", None)
            argv = [sys.executable, "-m", "PE.ops.backup.app_check", service]
            if with_media:
                env["UPLOAD_DIR"] = report["media_destination"]          # the RESTORED root, never the source
                argv += ["--media-root", report["media_destination"], "--media-inventory", str(inventory_file)]
            else:
                env.pop("UPLOAD_DIR", None)
            r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=1800, cwd=str(work))  # nosec B603  # this interpreter running PE.ops.backup.app_check; service is an argparse choice, the rest are paths; no shell
            lines = [ln for ln in r.stdout.splitlines() if ln.startswith("{")]
            out = json.loads(lines[-1]) if lines else {"error": r.stderr[-1500:]}
            if with_media:
                report["media_references"] = out.get("media")
            if r.returncode != 0 or not out.get("ok"):
                raise DrillFailed(f"application check failed: {json.dumps(out)[:1500]}")
            # an integrity check that read fewer rows than the backup holds proved nothing about the rest
            examined = out.get("examined") or {}
            short = {t: {"examined": n, "restored": manifest["row_counts"].get(t)} for t, n in examined.items()
                     if n != manifest["row_counts"].get(t)}
            if short:
                raise DrillFailed(f"the integrity checks did not examine every row: {short}")
            res = {"ready_status": out["ready_status"], "integrity": out["integrity"], "examined": examined}
            if with_media:
                m = out["media"]
                res["media"] = {k: m.get(k) for k in ("mount_root", "references", "local_files_referenced", "resolved",
                                                      "missing", "path_escapes", "sha256_checked", "sha256_mismatch",
                                                      "served_files_checked", "served_bytes_checked",
                                                      "missing_file_status")}
            return res

        steps = [("artifacts", artifacts), ("provision", provision), ("restore", restore),
                 ("model", model_check), ("data", data)]
        if with_media:
            steps.append(("media", media))
        steps.append(("app", app))
        for name, fn in steps:
            phase(name, fn)
        report["ok"] = True
    except DrillFailed as exc:
        report["ok"] = False
        report["failed"] = str(exc)
    finally:
        cleanup_errors = []
        clear.unlink(missing_ok=True)
        retained_media.unlink(missing_ok=True)
        inventory_file.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)          # nothing decrypted outlives the drill
        if os.path.lexists(work):
            cleanup_errors.append(f"the private work directory {work} could not be removed")
        report["rto_seconds"] = round(time.monotonic() - t_start, 3)
        if created and not keep:
            with admin.connect() as c:
                c.execute(text(f'DROP DATABASE IF EXISTS "{target_db}" WITH (FORCE)'))
        if published is not None and not keep:
            dest = Path(published["destination"])
            pfd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                MA.remove_tree_at(pfd, dest.name, tuple(published["identity"]))
                report["media_destination_removed"] = True
            except (OSError, MA.MediaError) as exc:
                cleanup_errors.append(f"the restored media directory {dest} was not removed: {exc}")
            finally:
                os.close(pfd)
        if drill_lock is not None:
            drill_lock.release()
            os.close(drill_lock.parent_dir_fd)
        admin.dispose()
        if cleanup_errors:
            report["cleanup_errors"] = cleanup_errors
            if report.get("ok"):
                report["ok"] = False
                report["failed"] = "cleanup"
        # A FULL recovery = every phase passed AND everything the service needs came back.
        if not report.get("ok"):
            report["full_recovery"] = False
            report["full_recovery_reason"] = f"the drill failed ({report.get('failed')})"
        elif with_media:
            report["full_recovery"] = True
            report["full_recovery_reason"] = "database and uploaded media restored, verified and served by the application"
        elif MEDIA_REQUIRED.get(service):
            report["full_recovery"] = False
            report["full_recovery_reason"] = ("database only: the uploaded media was not restored (--media-dest), so "
                                              "the application's uploads are NOT recovered")
        else:
            report["full_recovery"] = True
            report["full_recovery_reason"] = f"{service} keeps no local uploaded media: the database is its full state"
    return report


def write_drill_status(path: Path, report: dict) -> None:
    import time as _time
    st = {"ok": bool(report.get("ok")), "finished_at": _time.time(), "service": report.get("service"),
          "backup": report.get("backup"), "recovery_point": report.get("recovery_point"),
          "rto_seconds": report.get("rto_seconds"), "failed": report.get("failed"),
          "recovery_scope": report.get("recovery_scope"), "full_recovery": report.get("full_recovery"),
          "phases": {k: {"ok": v.get("ok"), "seconds": v.get("seconds")} for k, v in report.get("phases", {}).items()}}
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(st, indent=2, default=str))
    tmp.replace(path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True, type=Path)
    ap.add_argument("--service", required=True, choices=sorted(P.MODELS))
    ap.add_argument("--target-db", required=True)
    ap.add_argument("--admin-url-env", default="RESTORE_ADMIN_URL")
    ap.add_argument("--passphrase-file-env", default="BACKUP_PASSPHRASE_FILE")
    ap.add_argument("--runtime-password-env", default="RESTORE_RUNTIME_PASSWORD")
    ap.add_argument("--prefix", default="")
    ap.add_argument("--allow-same-cluster", action="store_true")
    ap.add_argument("--drop-after", action="store_true")
    ap.add_argument("--media-dest", type=Path, help="restore the set's uploaded media into this NEW directory "
                                                    "(must not exist; its parent must): a full recovery")
    ap.add_argument("--database-only", action="store_true", help="restore the database alone (explicit)")
    ap.add_argument("--media-dir-mode", default=oct(MA.DEFAULT_DIR_MODE), help="mode of restored directories")
    ap.add_argument("--media-file-mode", default=oct(MA.DEFAULT_FILE_MODE), help="mode of restored files")
    ap.add_argument("--media-reserve-gib", type=float, default=1.0,
                    help="free space the media restore must leave untouched (GiB, default %(default)s)")
    ap.add_argument("--report", type=Path)
    ap.add_argument("--status-file", type=Path, help="write the drill outcome for ops/preflight.py")
    a = ap.parse_args(argv)
    admin_url = os.environ.get(a.admin_url_env, "")
    pf = os.environ.get(a.passphrase_file_env, "")
    if not admin_url or not pf:
        print(f"error: {a.admin_url_env} and {a.passphrase_file_env} must be set", file=sys.stderr)
        return 2
    try:
        dmode, fmode = int(a.media_dir_mode, 8), int(a.media_file_mode, 8)
    except ValueError:
        print("error: --media-dir-mode / --media-file-mode must be octal modes", file=sys.stderr)
        return 2
    report = drill(a.manifest, a.service, a.target_db, admin_url, pf, prefix=a.prefix,
                   allow_same_cluster=a.allow_same_cluster,
                   runtime_password=os.environ.get(a.runtime_password_env) or None, keep=not a.drop_after,
                   media_dest=a.media_dest, database_only=a.database_only, media_dir_mode=dmode,
                   media_file_mode=fmode, media_reserve_bytes=int(a.media_reserve_gib * (1 << 30)))
    text_out = json.dumps(report, indent=2, default=str)
    if a.report:
        a.report.write_text(text_out)
    if a.status_file:
        write_drill_status(a.status_file, report)
    print(text_out)
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
