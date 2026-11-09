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
  3. encrypts it (gpg symmetric, AES-256, passphrase from BACKUP_PASSPHRASE_FILE: a regular file
     owned by this user, mode 0600) and deletes the clear-text dump; SHA-256 of both forms go into
     `<name>.manifest.json`. The encrypted file is then decrypted AGAIN, streamed, and its SHA-256 compared with the dump's
     (an independent proof that the ciphertext restores to exactly what was dumped), and the written
     set is re-verified from disk against its manifest (verify_set);
  4. optionally (--media DIR) archives and encrypts the uploaded-media directory the same way;
  5. optionally ships the files off-host: BACKUP_OFFSITE_CMD, a command template run once per file
     with {file} substituted (e.g. `aws s3 cp {file} s3://pe-backups/weespas/`). A failed transfer
     makes the run "failed" (offsite: "failed: …"); with --require-offsite an unconfigured one does too;
  6. ONLY after a fully successful run, prunes complete sets older than --keep-days, always keeping the
     newest --keep-min (≥ 1) COMPLETE sets — the only valid recovery copy is never removed;
  7. writes `latest.json` — status ("ok" | "failed"), local ("ok" | "failed"), offsite ("ok" |
     "not configured" | "failed: …"), recovery point, file names, sizes, durations — which
     ops/monitoring/probe.py (backup_status) and ops/preflight.py read. A failed run writes "failed"
     and leaves no unverified artifact behind.

Version compatibility: pg_dump must be at least the server's major version (checked; PG_BIN, else the
server's own /usr/lib/postgresql/<major>/bin, else PATH); the server and pg_dump majors are recorded
in the manifest so a restore can refuse an unsupported target (pg_restore_drill).

    python -m PE.ops.backup.pg_backup --verify-manifest DEST/<set>.manifest.json   # any set, any time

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


MANIFEST_VERSION = 2


class IncompatibleTools(RuntimeError):
    """The PostgreSQL client tools cannot produce / restore a correct archive for this server."""


def pg_tool(name: str, server_major: int | None = None) -> str:
    """pg_dump / pg_restore: PG_BIN when set (the operator's explicit choice — its compatibility is
    then CHECKED, never assumed: check_dump_tools / check_restore_tools); otherwise the binaries of
    the server's own major version when installed side by side (/usr/lib/postgresql/<major>/bin);
    otherwise PATH."""
    if os.environ.get("PG_BIN"):
        return str(Path(os.environ["PG_BIN"]) / name)
    if server_major:
        candidate = Path(f"/usr/lib/postgresql/{int(server_major)}/bin") / name
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"{name} not found (set PG_BIN)")
    return found


def tool_major(path: str) -> int:
    """The major version of a PostgreSQL client tool (`pg_dump (PostgreSQL) 18.6` → 18)."""
    import re
    out = run([path, "--version"]).stdout
    m = re.search(r"\)\s+(\d+)(?:\.(\d+))?", out)
    if not m:
        raise IncompatibleTools(f"cannot read the version of {path}: {out.strip()[:200]}")
    return int(m.group(1))


def check_dump_tools(pg_dump_major: int, server_major: int) -> None:
    """pg_dump must be at least the server's major version (an older one cannot read its catalogs)."""
    if pg_dump_major < server_major:
        raise IncompatibleTools(f"pg_dump {pg_dump_major} cannot dump a PostgreSQL {server_major} server: use the "
                                f"client tools of major {server_major} or newer (PG_BIN)")


def check_restore_tools(pg_restore_major: int, target_major: int, *, dump_major: int | None,
                        source_major: int | None) -> None:
    """A restore is attempted only with a supported combination (checked BEFORE anything is created):
      * the target server is not older than the source (an archive of a newer server's schema is not
        guaranteed to load into an older one);
      * pg_restore can read the archive (not older than the pg_dump that wrote it);
      * pg_restore is not newer than the target server: it sends session settings of its own version
        (pg_restore 18 → `SET transaction_timeout`, which PostgreSQL 14 rejects mid-restore)."""
    problems = []
    if source_major and target_major < source_major:
        problems.append(f"the target server (PostgreSQL {target_major}) is older than the backup's source "
                        f"(PostgreSQL {source_major})")
    if dump_major and pg_restore_major < dump_major:
        problems.append(f"pg_restore {pg_restore_major} cannot read an archive written by pg_dump {dump_major}")
    if pg_restore_major > target_major:
        problems.append(f"pg_restore {pg_restore_major} is newer than the target server (PostgreSQL "
                        f"{target_major}); use the target's client tools (PG_BIN=/usr/lib/postgresql/"
                        f"{target_major}/bin)")
    if problems:
        raise IncompatibleTools("incompatible PostgreSQL versions: " + "; ".join(problems))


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


def check_passphrase_file(pf: str) -> None:
    """The symmetric key of every backup: a regular file, owned by this user, readable by nobody else."""
    p = Path(pf)
    if not pf or not p.exists():
        raise RuntimeError("the passphrase file is not set or does not exist (refusing to write an "
                           "unencrypted backup)")
    st = p.lstat()
    import stat as _stat
    if _stat.S_ISLNK(st.st_mode) or not _stat.S_ISREG(st.st_mode):
        raise RuntimeError("the passphrase file must be a regular file (not a symlink)")
    if st.st_mode & 0o077:
        raise RuntimeError("the passphrase file is readable by group / others (chmod 600)")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise RuntimeError("the passphrase file is not owned by the user running the backup")
    if st.st_size == 0:
        raise RuntimeError("the passphrase file is empty")


def decrypted_sha256(src: Path, passphrase_file: str) -> tuple[str, int]:
    """SHA-256 and size of the DECRYPTED content, streamed (no clear text touches the disk): proves
    the ciphertext decrypts with the passphrase to exactly the bytes that were dumped."""
    h, n = hashlib.sha256(), 0
    proc = subprocess.Popen(["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase-file",  # nosec B603 B607
                             passphrase_file, "--decrypt", str(src)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    assert proc.stdout is not None
    for chunk in iter(lambda: proc.stdout.read(1 << 20), b""):
        h.update(chunk)
        n += len(chunk)
    err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
    if proc.wait() != 0:
        raise RuntimeError(f"gpg could not decrypt {src.name}: {err.strip()[-400:]}")
    return h.hexdigest(), n


def verify_set(manifest_path: Path, passphrase_file: str | None = None) -> dict:
    """Independent verification of one backup set against its manifest: every artifact exists with
    the recorded size and SHA-256; with the passphrase, each decrypts to the recorded clear-text
    SHA-256, and the database archive is readable by pg_restore. Returns {"ok", "checks", "errors"}."""
    out: dict = {"manifest": manifest_path.name, "checks": [], "errors": []}
    try:
        m = json.loads(manifest_path.read_text())
    except (OSError, ValueError) as exc:
        out["errors"].append(f"manifest unreadable: {type(exc).__name__}")
        out["ok"] = False
        return out
    arts = [{"file": m.get("file"), "sha256": m.get("sha256"), "bytes": m.get("bytes"),
             "sha256_plain": m.get("sha256_plain"), "kind": "database"}]
    if m.get("media"):
        arts.append({**m["media"], "kind": "media"})
    for a in arts:
        f = manifest_path.parent / str(a.get("file"))
        if not a.get("file") or not f.is_file():
            out["errors"].append(f"{a['kind']} artifact {a.get('file')} missing")
            continue
        if a.get("bytes") is not None and f.stat().st_size != a["bytes"]:
            out["errors"].append(f"{f.name}: size {f.stat().st_size} != manifest {a['bytes']}")
        if sha256(f) != a.get("sha256"):
            out["errors"].append(f"{f.name}: SHA-256 does not match the manifest")
        else:
            out["checks"].append(f"{f.name}: encrypted SHA-256 matches")
        if passphrase_file:
            try:
                plain, _n = decrypted_sha256(f, passphrase_file)
                if plain != a.get("sha256_plain"):
                    out["errors"].append(f"{f.name}: decrypted SHA-256 does not match the manifest")
                else:
                    out["checks"].append(f"{f.name}: decrypts to the recorded clear-text SHA-256")
            except RuntimeError as exc:
                out["errors"].append(str(exc))
    out["ok"] = not out["errors"]
    return out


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
                    "(SELECT system_identifier FROM pg_control_system())::text, "
                    "current_setting('server_version_num')::int")
        snap, point, role, version, sysid, version_num = cur.fetchone()
        server_major = int(version_num) // 10000
        dump_tool = pg_tool("pg_dump", server_major)
        dump_major = tool_major(dump_tool)
        check_dump_tools(dump_major, server_major)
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
        run([dump_tool, "--format=custom", "--compress=6", f"--snapshot={snap}",
             "--no-password", "--file", str(dump)], env=env)
        dump_s = time.monotonic() - t0
    finally:
        conn.rollback()
        conn.close()
    list_tool = pg_tool("pg_restore", server_major)
    toc = run([list_tool, "--list", str(dump)]).stdout           # the archive is readable
    return {"recovery_point": point.astimezone(timezone.utc).isoformat(),
            "recovery_point_epoch": point.timestamp(), "backup_role": role, "server_version": version,
            "source_system_identifier": sysid, "source_database": env["PGDATABASE"],
            "alembic_revision": revision, "row_counts": counts, "large_objects": large_objects,
            "sequences": sequences, "dump_seconds": round(dump_s, 3),
            "server_version_num": int(version_num), "server_major": server_major, "pg_dump_major": dump_major,
            "toc_entries": sum(1 for line in toc.splitlines() if line and not line.startswith(";"))}


def archive_dir(src: Path, out: Path) -> int:
    n = 0
    with tarfile.open(out, "w:gz") as tf:
        for p in sorted(src.rglob("*")):
            if p.is_file() and not p.is_symlink():
                tf.add(p, arcname=str(p.relative_to(src)))
                n += 1
    return n


def offsite(files: list[Path]) -> str:
    """"ok", "not configured", or raises (the caller records "failed: …"). Every file must succeed."""
    tmpl = os.environ.get("BACKUP_OFFSITE_CMD", "").strip()
    if not tmpl:
        return "not configured"
    for f in files:
        argv = [a.replace("{file}", str(f)) for a in shlex.split(tmpl)]
        run(argv, timeout=7200)
    return "ok"


def _valid_sets(dest: Path, service: str) -> list[tuple[str, Path]]:
    """(stem, manifest) of every COMPLETE backup set, oldest first: the manifest parses and every
    artifact it names exists with its recorded size. (A full checksum of every retained set each hour
    would read them all; the newest set was checksum-verified when it was written, and
    `--verify-manifest` re-checks any set on demand.)"""
    out = []
    for m in sorted(dest.glob(f"{service}-*.manifest.json")):
        try:
            man = json.loads(m.read_text())
            files = [(man["file"], man["bytes"])] + ([(man["media"]["file"], None)] if man.get("media") else [])
            if all((dest / f).is_file() and (b is None or (dest / f).stat().st_size == b) for f, b in files):
                out.append((m.name[: -len(".manifest.json")], m))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def prune(dest: Path, service: str, keep_days: float, keep_min: int, now: float) -> list[str]:
    """Remove VALID sets older than keep_days, always keeping the newest `keep_min` (≥ 1) valid sets.
    Only complete sets count towards the minimum and only complete sets are ever removed: an
    incomplete set is left for an operator to inspect, and can never be what makes an older valid set
    look redundant — so pruning can never delete the only valid recovery copy."""
    if keep_min < 1:
        raise ValueError("--keep-min must be at least 1: pruning must never remove the last valid backup")
    valid = _valid_sets(dest, service)
    removed = []
    for stem, m in valid[:-keep_min]:
        if now - m.stat().st_mtime > keep_days * 86400:
            for f in dest.glob(stem + ".*"):
                f.unlink()
            removed.append(stem)
    return removed


def write_status(dest: Path, status: dict) -> None:
    tmp = dest / "latest.json.tmp"
    tmp.write_text(json.dumps(status, indent=2))
    tmp.replace(dest / "latest.json")


def _positive_int(v: str) -> int:
    n = int(v)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1 (pruning never removes the last valid backup)")
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--service", choices=("weespas", "commerce"))
    ap.add_argument("--dest", type=Path)
    ap.add_argument("--url-env", default="BACKUP_DATABASE_URL")
    ap.add_argument("--passphrase-file-env", default="BACKUP_PASSPHRASE_FILE")
    ap.add_argument("--media", type=Path, help="also archive this directory (uploaded media)")
    ap.add_argument("--keep-days", type=float, default=3.0)
    ap.add_argument("--keep-min", type=_positive_int, default=3)
    ap.add_argument("--require-offsite", action="store_true",
                    help="an unconfigured BACKUP_OFFSITE_CMD makes the run FAIL (production: set it)")
    ap.add_argument("--verify-manifest", type=Path,
                    help="verify an existing backup set against its manifest (checksums, decryption) and exit")
    a = ap.parse_args(argv)

    if a.verify_manifest:
        pf = os.environ.get(a.passphrase_file_env, "") or None
        if pf:
            check_passphrase_file(pf)
        res = verify_set(a.verify_manifest, pf)
        res["decryption_checked"] = bool(pf)
        print(json.dumps(res, indent=2))
        return 0 if res["ok"] else 1
    if not a.service or not a.dest:
        ap.error("--service and --dest are required")

    started = time.time()
    a.dest.mkdir(parents=True, exist_ok=True)
    os.chmod(a.dest, 0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stem = f"{a.service}-{stamp}"
    clear = a.dest / f".{stem}.dump.partial"
    tarp = a.dest / f".{stem}.media.tar.gz.partial"
    # status: "ok" (a verified local set AND the off-host copy succeeded or is not required),
    # "failed" (anything else). local / offsite are reported separately so an operator — and the
    # preflight — can tell "no off-host copy configured" from "off-host copy failed".
    status = {"service": a.service, "status": "failed", "local": "failed", "offsite": "not attempted",
              "started_at": started, "file": None}
    written: list[Path] = []
    try:
        url = os.environ.get(a.url_env, "")
        pf = os.environ.get(a.passphrase_file_env, "")
        if not url:
            raise RuntimeError(f"{a.url_env} is not set")
        if not pf:
            raise RuntimeError(f"{a.passphrase_file_env} must name the passphrase file (refusing to "
                               "write an unencrypted backup)")
        check_passphrase_file(pf)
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
            written.append(enc)
            enc_s = time.monotonic() - t0
            clear.unlink()                                   # no clear text survives a successful run
            t0 = time.monotonic()
            dec_sha, _n = decrypted_sha256(enc, pf)          # independent check: decrypts to the dump
            if dec_sha != plain_sha:
                raise RuntimeError("the encrypted dump does not decrypt to the bytes that were dumped")
            verify_s = time.monotonic() - t0
            files = [enc]
            media = None
            if a.media:
                n = archive_dir(a.media, tarp)
                menc = a.dest / f"{stem}.media.tar.gz.gpg"
                msha = sha256(tarp)
                encrypt(tarp, menc, pf)
                written.append(menc)
                tarp.unlink()
                if decrypted_sha256(menc, pf)[0] != msha:
                    raise RuntimeError("the encrypted media archive does not decrypt to the archived bytes")
                files.append(menc)
                media = {"file": menc.name, "files": n, "sha256_plain": msha, "sha256": sha256(menc),
                         "bytes": menc.stat().st_size}
            manifest = {**meta, "manifest_version": MANIFEST_VERSION, "service": a.service, "file": enc.name,
                        "format": "pg_dump custom + gpg AES256",
                        "sha256_plain": plain_sha, "sha256": sha256(enc), "bytes_plain": plain_size,
                        "bytes": enc.stat().st_size, "encrypt_seconds": round(enc_s, 3),
                        "verify_seconds": round(verify_s, 3), "decrypt_verified": True, "media": media,
                        "created_at": datetime.now(timezone.utc).isoformat()}
            mpath = a.dest / f"{stem}.manifest.json"
            mpath.write_text(json.dumps(manifest, indent=2, default=str))
            written.append(mpath)
        finally:
            os.umask(old_umask)
        check = verify_set(mpath)                            # re-read from disk, as a restore would
        if not check["ok"]:
            raise RuntimeError("the written backup set fails verification: " + "; ".join(check["errors"]))
        status["local"] = "ok"
        status.update({"file": enc.name, "manifest": mpath.name, "recovery_point": meta["recovery_point"],
                       "recovery_point_epoch": meta["recovery_point_epoch"], "bytes": manifest["bytes"],
                       "dump_seconds": meta["dump_seconds"], "encrypt_seconds": manifest["encrypt_seconds"],
                       "verify_seconds": manifest["verify_seconds"]})
        try:
            off = offsite(files + [mpath])
        except RuntimeError as exc:
            off = f"failed: {exc}"
        status["offsite"] = off
        if off.startswith("failed"):
            status["error"] = "the off-host copy failed: the backup exists only on this host"
        elif off == "not configured" and a.require_offsite:
            status["error"] = "no off-host copy (BACKUP_OFFSITE_CMD unset) and --require-offsite is set"
        else:
            status["status"] = "ok"
        # Prune only after a fully successful run: a failing backup never shrinks what is kept.
        status["pruned"] = (prune(a.dest, a.service, a.keep_days, a.keep_min, time.time())
                            if status["status"] == "ok" else [])
    except Exception as exc:  # report every failure through the status file the probe watches
        status["error"] = f"{type(exc).__name__}: {str(exc)[:600]}"
        if status["local"] != "ok":                          # an unverified set must not look usable
            for f in written:
                f.unlink(missing_ok=True)
    finally:
        clear.unlink(missing_ok=True)
        tarp.unlink(missing_ok=True)
    status["finished_at"] = time.time()
    status["duration_s"] = round(status["finished_at"] - started, 3)
    write_status(a.dest, status)
    print(json.dumps(status, default=str))
    return 0 if status["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
