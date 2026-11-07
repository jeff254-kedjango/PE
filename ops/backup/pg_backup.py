"""Encrypted, verifiable logical backup of one Weespas service database (ops/README.md, "Backup").

    export BACKUP_DATABASE_URL=postgresql://weespas_backup@db:5432/weespas   # password: PGPASSFILE
    export BACKUP_PASSPHRASE_FILE=/run/secrets/pe-backup-passphrase           # 0600, secret store
    python -m PE.ops.backup.pg_backup --service weespas --dest /var/backups/pe/weespas

Connects as the service's BACKUP role (ops/db/privileges.py: SELECT on its own database's tables,
sequences and large objects only, BYPASSRLS, member of no role, owns nothing). One run:

  0. checks the credential first (privileges.backup_self_check, from effective privileges) and
     REFUSES to dump — status "failed", findings listed — if it can write, administer, own, grant,
     belongs to any role (e.g. the previous model's cluster-wide pg_read_all_data), or cannot read
     every table, sequence and large object of the database (the dump would fail or be partial);
  1. opens a REPEATABLE READ, READ ONLY transaction with row_security=off (a row-level-security
     filter is an ERROR, never a silently smaller count) and exports its snapshot. In THAT snapshot
     it records the recovery point (the transaction's start time), the Alembic revision (weespas),
     the exact row count of every table in the schema, every large object's size and SHA-256, and
     every sequence's last_value / is_called (sequences are not transactional: read just before the
     dump reads them, so the dumped value is never smaller);
  2. `pg_dump --snapshot=<it>` (custom format) — so the dump, the counts and the recovery point all
     describe the same instant; `pg_restore --list` must then read the archive (structural check);
  3. encrypts it (gpg symmetric, AES-256, passphrase from BACKUP_PASSPHRASE_FILE) and deletes the
     clear-text dump; SHA-256 of both forms go into `<name>.manifest.json`;
  4. optionally (--media DIR) archives and encrypts the uploaded-media directory the same way;
  5. optionally ships both files off-host: BACKUP_OFFSITE_CMD, a command template run once per file
     with {file} substituted (e.g. `aws s3 cp {file} s3://pe-backups/weespas/`);
  6. prunes local backups older than --keep-days, always keeping the newest --keep-min;
  7. writes `latest.json` — status, recovery point, file names, sizes, durations, off-host result —
     which ops/monitoring/probe.py (backup_status) alerts on. A failed run writes status "failed".

Credentials never appear on a command line: the password reaches pg_dump through PGPASSFILE /
PGPASSWORD in its environment, the passphrase as a file descriptor path. Exit status: 0 ok, 1 failed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess  # nosec B404: runs pg_dump / pg_restore / gpg with fixed argument vectors
import sys
import tarfile
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

GPG_ARGS = ["--batch", "--yes", "--quiet", "--pinentry-mode", "loopback", "--symmetric",
            "--cipher-algo", "AES256", "--s2k-mode", "3", "--s2k-digest-algo", "SHA512",
            "--s2k-count", "65011712"]


def pg_tool(name: str) -> str:
    """pg_dump / pg_restore of the server's major version: PG_BIN, else PATH."""
    if os.environ.get("PG_BIN"):
        return str(Path(os.environ["PG_BIN"]) / name)
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"{name} not found (set PG_BIN)")
    return found


def libpq_env(url: str) -> dict:
    """PG* variables for a child process from a postgresql:// URL (never argv)."""
    u = urllib.parse.urlparse(url.replace("postgresql+psycopg2://", "postgresql://", 1))
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG") or k in ("PGPASSFILE", "PG_BIN")}
    env.update({"PGHOST": u.hostname or "127.0.0.1", "PGPORT": str(u.port or 5432),
                "PGDATABASE": u.path.lstrip("/"), "PGUSER": urllib.parse.unquote(u.username or "")})
    if u.password:
        env["PGPASSWORD"] = urllib.parse.unquote(u.password)
    return env


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(argv: list[str], env: dict | None = None, timeout: int = 7200) -> subprocess.CompletedProcess:
    r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout)  # nosec B603
    if r.returncode != 0:
        # stderr of these tools names files, roles and objects — never the password (it is not in argv)
        raise RuntimeError(f"{Path(argv[0]).name} failed (exit {r.returncode}): {r.stderr.strip()[-800:]}")
    return r


def encrypt(src: Path, dst: Path, passphrase_file: str) -> None:
    run(["gpg", *GPG_ARGS, "--passphrase-file", passphrase_file, "--output", str(dst), str(src)])


def decrypt(src: Path, dst: Path, passphrase_file: str) -> None:
    run(["gpg", "--batch", "--yes", "--quiet", "--pinentry-mode", "loopback", "--passphrase-file",
         passphrase_file, "--output", str(dst), "--decrypt", str(src)])


def check_credential(url: str, schema: str) -> None:
    """Refuse an over-privileged or insufficient backup credential before anything is dumped."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from PE.ops.db.privileges import backup_self_check
    eng = create_engine(url.replace("postgresql://", "postgresql+psycopg2://", 1), poolclass=NullPool)
    try:
        with eng.connect() as c:
            findings = backup_self_check(c, schema=schema)
    finally:
        eng.dispose()
    if findings:
        raise RuntimeError("refusing to back up with this credential: " + "; ".join(findings))


def _large_objects(conn) -> dict:
    """{oid: {bytes, sha256}} of every large object, read through the snapshot (read-only)."""
    cur = conn.cursor()
    cur.execute("SELECT oid FROM pg_largeobject_metadata ORDER BY 1")
    out = {}
    for (oid,) in cur.fetchall():
        h, n = hashlib.sha256(), 0
        lo = conn.lobject(oid, "rb")
        try:
            while chunk := lo.read(1 << 20):
                h.update(chunk)
                n += len(chunk)
        finally:
            lo.close()
        out[str(oid)] = {"bytes": n, "sha256": h.hexdigest()}
    return out


def _sequences(cur, schema: str) -> dict:
    from psycopg2 import sql
    cur.execute("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = %s AND c.relkind = 'S' ORDER BY 1""", (schema,))
    out = {}
    for (name,) in cur.fetchall():
        cur.execute(sql.SQL("SELECT last_value, is_called FROM {}").format(sql.Identifier(schema, name)))
        last, called = cur.fetchone()
        out[name] = {"last_value": int(last), "is_called": bool(called)}
    return out


def snapshot_and_dump(url: str, dump: Path) -> dict:
    import psycopg2
    env = libpq_env(url)
    conn = psycopg2.connect(host=env["PGHOST"], port=env["PGPORT"], dbname=env["PGDATABASE"],
                            user=env["PGUSER"], password=env.get("PGPASSWORD"),
                            options="-c row_security=off")
    try:
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True)
        cur = conn.cursor()
        cur.execute("SELECT pg_export_snapshot(), now(), current_user, current_setting('server_version'), "
                    "(SELECT system_identifier FROM pg_control_system())::text")
        snap, point, role, version, sysid = cur.fetchone()
        cur.execute("SELECT to_regclass('public.alembic_version') IS NOT NULL")
        revision = None
        if cur.fetchone()[0]:
            cur.execute("SELECT version_num FROM alembic_version")
            revision = (cur.fetchone() or [None])[0]
        cur.execute("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public' AND c.relkind IN ('r','p') ORDER BY 1""")
        counts = {}
        from psycopg2 import sql
        for (t,) in cur.fetchall():
            # the identifier is quoted by the driver (a table name is data, even from the catalog)
            cur.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("public", t)))
            counts[t] = cur.fetchone()[0]
        large_objects = _large_objects(conn)
        sequences = _sequences(cur, "public")
        t0 = time.monotonic()
        run([pg_tool("pg_dump"), "--format=custom", "--compress=6", f"--snapshot={snap}",
             "--no-password", "--file", str(dump)], env=env)
        dump_s = time.monotonic() - t0
    finally:
        conn.rollback()
        conn.close()
    run([pg_tool("pg_restore"), "--list", str(dump)])           # the archive is readable
    return {"recovery_point": point.astimezone(timezone.utc).isoformat(),
            "recovery_point_epoch": point.timestamp(), "backup_role": role, "server_version": version,
            "source_system_identifier": sysid, "source_database": env["PGDATABASE"],
            "alembic_revision": revision, "row_counts": counts, "large_objects": large_objects,
            "sequences": sequences, "dump_seconds": round(dump_s, 3)}


def archive_dir(src: Path, out: Path) -> int:
    n = 0
    with tarfile.open(out, "w:gz") as tf:
        for p in sorted(src.rglob("*")):
            if p.is_file() and not p.is_symlink():
                tf.add(p, arcname=str(p.relative_to(src)))
                n += 1
    return n


def offsite(files: list[Path]) -> str:
    tmpl = os.environ.get("BACKUP_OFFSITE_CMD", "").strip()
    if not tmpl:
        return "not configured"
    for f in files:
        argv = [a.replace("{file}", str(f)) for a in shlex.split(tmpl)]
        run(argv, timeout=7200)
    return "ok"


def prune(dest: Path, service: str, keep_days: float, keep_min: int, now: float) -> list[str]:
    sets = sorted(dest.glob(f"{service}-*.manifest.json"))
    removed = []
    for m in sets[:-keep_min] if keep_min else sets:
        if now - m.stat().st_mtime > keep_days * 86400:
            stem = m.name[: -len(".manifest.json")]
            for f in dest.glob(stem + "*"):
                f.unlink()
            removed.append(stem)
    return removed


def write_status(dest: Path, status: dict) -> None:
    tmp = dest / "latest.json.tmp"
    tmp.write_text(json.dumps(status, indent=2))
    tmp.replace(dest / "latest.json")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--service", required=True, choices=("weespas", "commerce"))
    ap.add_argument("--dest", required=True, type=Path)
    ap.add_argument("--url-env", default="BACKUP_DATABASE_URL")
    ap.add_argument("--passphrase-file-env", default="BACKUP_PASSPHRASE_FILE")
    ap.add_argument("--media", type=Path, help="also archive this directory (uploaded media)")
    ap.add_argument("--keep-days", type=float, default=3.0)
    ap.add_argument("--keep-min", type=int, default=3)
    a = ap.parse_args(argv)

    started = time.time()
    a.dest.mkdir(parents=True, exist_ok=True)
    os.chmod(a.dest, 0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stem = f"{a.service}-{stamp}"
    clear = a.dest / f".{stem}.dump.partial"
    status = {"service": a.service, "status": "failed", "started_at": started, "file": None}
    try:
        url = os.environ.get(a.url_env, "")
        pf = os.environ.get(a.passphrase_file_env, "")
        if not url:
            raise RuntimeError(f"{a.url_env} is not set")
        if not pf or not Path(pf).is_file():
            raise RuntimeError(f"{a.passphrase_file_env} must name the passphrase file (refusing to "
                               "write an unencrypted backup)")
        if Path(pf).stat().st_mode & 0o077:
            raise RuntimeError("the passphrase file is readable by group / others (chmod 600)")
        from PE.ops.db.privileges import MODELS
        check_credential(url, MODELS[a.service].schema)
        old_umask = os.umask(0o077)
        try:
            meta = snapshot_and_dump(url, clear)
            enc = a.dest / f"{stem}.dump.gpg"
            plain_sha = sha256(clear)
            plain_size = clear.stat().st_size
            t0 = time.monotonic()
            encrypt(clear, enc, pf)
            enc_s = time.monotonic() - t0
            clear.unlink()
            files = [enc]
            media = None
            if a.media:
                tarp = a.dest / f".{stem}.media.tar.gz.partial"
                n = archive_dir(a.media, tarp)
                menc = a.dest / f"{stem}.media.tar.gz.gpg"
                msha = sha256(tarp)
                encrypt(tarp, menc, pf)
                tarp.unlink()
                files.append(menc)
                media = {"file": menc.name, "files": n, "sha256_plain": msha, "sha256": sha256(menc)}
            manifest = {**meta, "service": a.service, "file": enc.name, "format": "pg_dump custom + gpg AES256",
                        "sha256_plain": plain_sha, "sha256": sha256(enc), "bytes_plain": plain_size,
                        "bytes": enc.stat().st_size, "encrypt_seconds": round(enc_s, 3), "media": media,
                        "created_at": datetime.now(timezone.utc).isoformat()}
            mpath = a.dest / f"{stem}.manifest.json"
            mpath.write_text(json.dumps(manifest, indent=2, default=str))
        finally:
            os.umask(old_umask)
        try:
            off = offsite(files + [mpath])
        except RuntimeError as exc:
            off = f"failed: {exc}"
        removed = prune(a.dest, a.service, a.keep_days, a.keep_min, time.time())
        status.update({"status": "ok" if not off.startswith("failed") else "failed", "file": enc.name,
                       "manifest": mpath.name, "recovery_point": meta["recovery_point"],
                       "recovery_point_epoch": meta["recovery_point_epoch"], "bytes": manifest["bytes"],
                       "offsite": off, "pruned": removed})
    except Exception as exc:  # report every failure through the status file the probe watches
        status["error"] = f"{type(exc).__name__}: {str(exc)[:600]}"
        clear.unlink(missing_ok=True)
    status["finished_at"] = time.time()
    status["duration_s"] = round(status["finished_at"] - started, 3)
    write_status(a.dest, status)
    print(json.dumps(status, default=str))
    return 0 if status["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
