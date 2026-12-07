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
     `<name>.manifest.json`. The written set is then verified COMPLETELY from disk (verify_set):
     every artifact a plain regular file inside the set directory with its recorded size and SHA-256,
     decrypted (into a private 0700 directory, file 0600, removed afterwards) to its recorded
     clear-text SHA-256, and the dump listed by a compatible `pg_restore --list`; the media archive
     streamed through a gzip-tar reader. Anything less than "verified" fails the run;
  4. optionally (--media DIR) archives the uploaded-media directory (ops/backup/media_archive.py):
     one streamed pass — walk, read each file ONCE (O_NOFOLLOW, fstat before / after: a file that
     changes, grows or shrinks while read fails the run), tar + gzip + gpg, no clear-text archive on
     disk — with an authenticated per-file inventory (path, size, SHA-256) as the archive's last
     member, bound to this set (set_id, service, the dump's clear-text SHA-256). The whole tree is then
     re-stat-ed: anything added, removed or modified during the run fails it (SourceChanged). For
     weespas, every "/uploads/…" reference in the database SNAPSHOT (media_refs.COLUMNS, read in the
     dump's own transaction) must be a file of that inventory with its recorded size — otherwise the
     two artifacts are not one recovery point and the run fails (quiesce uploads: ops/RUNBOOKS.md);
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
        # exit 0 verified · 3 incomplete (no BACKUP_PASSPHRASE_FILE: ciphertext checksums only) · 1 failed

Credentials never appear on a command line: the password reaches pg_dump through PGPASSFILE /
PGPASSWORD in its environment, the passphrase as a file descriptor path. Exit status: 0 ok, 1 failed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess  # nosec B404  # runs pg_dump / pg_restore / gpg with fixed argument vectors
import sys
import tarfile
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

GPG_ARGS = ["--batch", "--yes", "--quiet", "--pinentry-mode", "loopback", "--symmetric",
            "--cipher-algo", "AES256", "--s2k-mode", "3", "--s2k-digest-algo", "SHA512",
            "--s2k-count", "65011712"]


# The media artifact: the same cipher and key derivation; gpg's own compression layer is off — the
# payload is a gzip stream of already-compressed media (ops/README.md, "Uploaded media").
MEDIA_GPG_ARGS = GPG_ARGS + ["--compress-algo", "none"]
# media_archive.ARCHIVE_FORMAT / DEFAULT_COMPRESS_LEVEL, repeated here so that a database-only run never
# imports the media code (measured: ~10-15 ms per invocation; tests assert the values agree).
MEDIA_ARCHIVE_FORMAT = "weespas-media-archive/2"
MEDIA_DEFAULT_COMPRESS_LEVEL = 0


def _media():
    from PE.ops.backup import media_archive
    return media_archive

MANIFEST_VERSION = 2          # additive fields since: set_id; the media entry carries its own "format"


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
    r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout)  # nosec B603  # argv list, no shell; callers pass pg_tool() binaries or gpg with literal options and file paths, secrets via env / files; offsite() passes the operator-configured BACKUP_OFFSITE_CMD split by shlex (deployment configuration, never request data)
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


# ---- backup-set verification -------------------------------------------------------------------
#
# One implementation, used by the backup run itself (after writing a set), by `--verify-manifest`
# (any set, any time), by _valid_sets (retention) for the structural part, and by the restore drill
# (before it creates anything). Verification STATES — never collapsed into a bare ok:
#
#   "verified"    every artifact exists inside the set directory as a regular file with its recorded
#                 size and SHA-256; each decrypts with the passphrase to its recorded clear-text
#                 SHA-256; the database dump is a custom-format archive that a compatible pg_restore
#                 actually lists; the media archive (if any) is a readable gzip tar with the recorded
#                 number of files. Exit 0.
#   "incomplete"  nothing failed, but not everything could be checked (no passphrase given: checksums
#                 of the ciphertext only; or the manifest predates the version metadata needed to pick
#                 a compatible pg_restore). Exit 3 — never reported as verified.
#   "failed"      anything checked was wrong (malformed manifest, unsafe or missing artifact, size,
#                 checksum, decryption, archive unreadable, incompatible or unavailable pg_restore).
#                 Exit 1.
#
# A successful `pg_restore --list` proves the archive is READABLE by that pg_restore — not that it can
# be restored into every server version: the restore drill keeps its stricter source / target / client
# checks (check_restore_tools).

VERIFIED, INCOMPLETE, FAILED = "verified", "incomplete", "failed"
_ARTIFACT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
DB_SUFFIX = ".dump.gpg"
MEDIA_SUFFIX = ".media.tar.gz.gpg"
VERIFY_TIMEOUT_S = 3600


class UnsafeArtifact(ValueError):
    """A manifest names an artifact that is not a plain regular file inside its backup-set directory."""


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def manifest_errors(m) -> list[str]:
    """Structural validation of a manifest BEFORE any of its values is used (as a path, a size, a
    checksum or a version). Empty = well-formed."""
    if not isinstance(m, dict):
        return ["the manifest is not a JSON object"]
    errs = []

    def artifact(entry: dict, kind: str, suffix: str):
        name = entry.get("file")
        if not isinstance(name, str) or not name:
            errs.append(f"{kind} artifact: missing file name")
        elif not _ARTIFACT_NAME.match(name) or ".." in name or not name.endswith(suffix):
            errs.append(f"{kind} artifact: invalid file name {name[:80]!r} (a plain name ending in {suffix} "
                        "inside the backup-set directory is required)")
        for key in ("sha256", "sha256_plain"):
            if not isinstance(entry.get(key), str) or not _SHA256_HEX.match(entry[key]):
                errs.append(f"{kind} artifact: {key} is not a SHA-256 hex digest")
        size = entry.get("bytes")
        if kind == "database" and size is None:
            errs.append("database artifact: recorded size (bytes) missing")
        if size is not None and (not _is_int(size) or size < 0):
            errs.append(f"{kind} artifact: recorded size is not a non-negative integer")
    artifact(m, "database", DB_SUFFIX)
    media = m.get("media")
    if media is not None:
        if not isinstance(media, dict):
            errs.append("media: not an object")
        else:
            artifact(media, "media", MEDIA_SUFFIX)
            if "files" in media and (not _is_int(media["files"]) or media["files"] < 0):
                errs.append("media artifact: files is not a non-negative integer")
            if media.get("file") == m.get("file"):
                errs.append("media and database artifacts name the same file")
            if "format" in media:
                if media["format"] != MEDIA_ARCHIVE_FORMAT:
                    errs.append(f"media artifact: unknown format {str(media['format'])[:40]!r}")
                for key in ("files", "dirs", "content_bytes", "bytes_plain", "bytes"):
                    if not _is_int(media.get(key)) or media[key] < 0:
                        errs.append(f"media artifact: {key} is not a non-negative integer")
                if not isinstance(media.get("inventory_sha256"), str) or not _SHA256_HEX.match(media["inventory_sha256"]):
                    errs.append("media artifact: inventory_sha256 is not a SHA-256 hex digest")
                if not isinstance(m.get("set_id"), str) or not m["set_id"]:
                    errs.append("media artifact: the manifest names no set_id to bind the inventory to")
    for key in ("pg_dump_major", "server_major"):
        v = m.get(key)
        if v is not None and (not _is_int(v) or not 9 <= v <= 99):
            errs.append(f"{key} is not a PostgreSQL major version")
    return errs


def safe_artifact(set_dir: Path, name: str) -> Path:
    """The artifact `name` of the set in `set_dir`, refusing anything but a plain regular file directly
    inside it: no absolute path, separator, traversal or hidden name (manifest_errors), no symlink (it
    is never followed — lstat), and the resolved path must still be inside the set directory."""
    if not isinstance(name, str) or not _ARTIFACT_NAME.match(name) or ".." in name:
        raise UnsafeArtifact(f"invalid artifact name {str(name)[:80]!r}")
    base = set_dir.resolve()
    p = base / name
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        raise UnsafeArtifact(f"artifact {name} missing") from None
    import stat as _stat
    if _stat.S_ISLNK(st.st_mode):
        raise UnsafeArtifact(f"artifact {name} is a symbolic link (not followed)")
    if not _stat.S_ISREG(st.st_mode):
        raise UnsafeArtifact(f"artifact {name} is not a regular file")
    if p.resolve().parent != base:
        raise UnsafeArtifact(f"artifact {name} resolves outside the backup-set directory")
    return p


def _kill_group(proc) -> None:
    """Kill the child AND everything it started: the tools run in their own session (process group),
    so a grandchild holding a pipe open cannot keep the caller waiting past its timeout."""
    import signal
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        try:
            proc.kill()
        except OSError:
            pass


class _Watchdog:
    """Kills a child (and its process group) that outlives `timeout` seconds: a hung gpg / pg_restore
    is a failure, and the wait for it is bounded."""

    def __init__(self, proc, timeout: float):
        import threading
        self.fired = False
        self._proc = proc
        self._t = threading.Timer(timeout, self._kill)
        self._t.daemon = True
        self._t.start()

    def _kill(self):
        self.fired = True
        _kill_group(self._proc)

    def cancel(self):
        self._t.cancel()


def _gpg_decrypt_cmd(src: Path, passphrase_file: str) -> list[str]:
    return ["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase-file", passphrase_file,
            "--decrypt", str(src)]


class _HashingReader:
    """A file-like reader that hashes everything read through it (streamed media verification)."""

    def __init__(self, raw):
        self.raw, self.h, self.n = raw, hashlib.sha256(), 0

    def read(self, size=-1):
        b = self.raw.read(size)
        self.h.update(b)
        self.n += len(b)
        return b

    def drain(self):
        while self.read(1 << 20):
            pass


def private_decrypt(src: Path, passphrase_file: str, *, work_root: Path | None = None,
                    timeout: float = VERIFY_TIMEOUT_S):
    """Context manager: decrypt `src` into a file that only this user can read, inside a fresh private
    directory (0700, the file 0600, created exclusively), yield (path, sha256, size), and REMOVE both on
    exit — success, failure, timeout or exception alike. Nothing decrypted is ever printed."""
    import contextlib
    import tempfile

    @contextlib.contextmanager
    def _cm():
        d = Path(tempfile.mkdtemp(prefix="pe-verify-", dir=str(work_root) if work_root else None))
        os.chmod(d, 0o700)
        out = d / "plain"
        try:
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                proc = subprocess.Popen(_gpg_decrypt_cmd(src, passphrase_file), stdout=fd,  # nosec B603, B607  # argv list from _gpg_decrypt_cmd (literal gpg options + two paths), no shell; gpg is the operator's PATH gpg
                                        stderr=subprocess.PIPE, start_new_session=True)
                dog = _Watchdog(proc, timeout)
                try:
                    _o, err = proc.communicate()
                finally:
                    dog.cancel()
            finally:
                os.close(fd)
            if dog.fired:
                raise RuntimeError(f"decrypting {src.name} timed out after {timeout:.0f}s")
            if proc.returncode != 0:
                raise RuntimeError(f"gpg failed to decrypt {src.name} (wrong passphrase or damaged file): "
                                   f"{err.decode(errors='replace').strip()[-300:]}")
            yield out, sha256(out), out.stat().st_size
        finally:
            try:
                out.unlink(missing_ok=True)
            finally:
                try:
                    d.rmdir()
                except OSError:                              # a stray file: remove the whole directory
                    shutil.rmtree(d, ignore_errors=True)
    return _cm()


def archive_toc_entries(dump: Path, pg_restore: str, *, timeout: float = VERIFY_TIMEOUT_S) -> int:
    """`pg_restore --list` on the clear-text dump: the number of TOC entries. Raises RuntimeError if
    pg_restore cannot read it as an archive (or lists nothing)."""
    try:
        proc = subprocess.Popen([pg_restore, "--list", str(dump)], stdout=subprocess.PIPE,  # nosec B603  # pg_restore is the pg_tool() path, --list is literal, dump is a file path; no shell
                                stderr=subprocess.PIPE, text=True, start_new_session=True)
    except OSError as exc:
        raise RuntimeError(f"pg_restore could not be run ({type(exc).__name__})") from None
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        proc.communicate()
        raise RuntimeError(f"pg_restore --list timed out after {timeout:.0f}s") from None
    except BaseException:
        _kill_group(proc)
        proc.wait()
        raise
    if proc.returncode != 0:
        raise RuntimeError("pg_restore cannot read the database archive: "
                           f"{stderr.strip().replace(str(dump), '<archive>')[-400:]}")
    n = sum(1 for line in stdout.splitlines() if line.strip() and not line.startswith(";"))
    if n == 0:
        raise RuntimeError("pg_restore lists no entries in the database archive")
    return n


def select_list_tool(m: dict, pg_restore: str | None = None) -> tuple[str, int]:
    """A pg_restore that can READ this manifest's archive: not older than the pg_dump that wrote it
    (selected by the recorded version: PG_BIN, else /usr/lib/postgresql/<pg_dump_major>/bin, else PATH).
    Raises IncompatibleTools — never a silent best effort."""
    dump_major = m.get("pg_dump_major")
    try:
        tool = pg_restore or pg_tool("pg_restore", dump_major)
    except RuntimeError as exc:
        raise IncompatibleTools(f"no pg_restore available: {exc}") from None
    try:
        major = tool_major(tool)
    except IncompatibleTools:
        raise
    except (OSError, RuntimeError) as exc:            # missing / not executable / failing binary
        raise IncompatibleTools(f"pg_restore at {tool} is unavailable ({type(exc).__name__})") from None
    if dump_major and major < dump_major:
        raise IncompatibleTools(f"pg_restore {major} cannot read an archive written by pg_dump {dump_major}")
    return tool, major


def verify_set(manifest_path: Path, passphrase_file: str | None = None, *, pg_restore: str | None = None,
               work_root: Path | None = None, keep_dump_as: Path | None = None,
               keep_media_as: Path | None = None, timeout: float = VERIFY_TIMEOUT_S) -> dict:
    """Verify one backup set against its manifest (states: see the block comment above).

    Returns {"state", "ok", "complete", "checks", "errors", "not_verified", ...}: `ok` = nothing
    failed; `complete` = state "verified". `pg_restore`: a specific client (the restore drill passes
    the one it checked against its target). `keep_dump_as`: after a COMPLETE verification, move the
    verified clear-text dump there (the drill restores exactly the bytes it verified); otherwise the
    decrypted dump never outlives this call. `keep_media_as`: the same for the media archive (format 2
    only) — decrypted ONCE, verified completely while being written there (0600 in a 0700 directory
    under work_root), kept only if the whole set verified.

    Media verification states (out["media"]["state"]): "verified" (format 2: every member validated
    and hashed, inventory authenticated, bound to this set and matched file by file), "archive-only"
    (a legacy archive without inventory: the archive checksum, gzip-tar structure and file count only
    — reported in not_verified with code "legacy-media", so the set is INCOMPLETE, never "verified")."""
    out: dict = {"manifest": manifest_path.name, "checks": [], "errors": [], "not_verified": [],
                 "not_verified_codes": []}

    def done():
        if out["errors"]:                     # nothing decrypted is handed on from a failed verification
            for kept in (keep_dump_as, keep_media_as):
                if kept is not None:
                    Path(kept).unlink(missing_ok=True)
        out["ok"] = not out["errors"]
        out["state"] = FAILED if out["errors"] else (INCOMPLETE if out["not_verified"] else VERIFIED)
        out["complete"] = out["state"] == VERIFIED
        return out

    try:
        m = json.loads(manifest_path.read_text())
    except (OSError, ValueError) as exc:
        out["errors"].append(f"manifest unreadable: {type(exc).__name__}")
        return done()
    errs = manifest_errors(m)
    if errs:
        out["errors"] += [f"malformed manifest: {e}" for e in errs]
        return done()
    set_dir = manifest_path.parent
    arts = [{**{k: m.get(k) for k in ("file", "sha256", "sha256_plain", "bytes")}, "kind": "database"}]
    if m.get("media"):
        arts.append({**m["media"], "kind": "media"})
    present = {}
    for a in arts:
        try:
            f = safe_artifact(set_dir, a["file"])
        except UnsafeArtifact as exc:
            out["errors"].append(f"{a['kind']} {exc}")
            continue
        size = f.stat().st_size
        if a.get("bytes") is not None and size != a["bytes"]:
            out["errors"].append(f"{f.name}: size {size} != manifest {a['bytes']}")
            continue
        if sha256(f) != a["sha256"]:
            out["errors"].append(f"{f.name}: SHA-256 does not match the manifest (the encrypted file checksum "
                                 "does not match its record)")
            continue
        out["checks"].append(f"{f.name}: encrypted SHA-256 matches")
        present[a["kind"]] = (f, a)
    if out["errors"]:
        return done()
    if not passphrase_file:
        out["not_verified"].append("decryption, clear-text checksums and archive readability (no passphrase "
                                   "given): checksums of the encrypted files only")
        out["not_verified_codes"].append("no-passphrase")
        if "media" in present:
            out["media"] = {"state": "checksum-only"}
        return done()

    tool = None
    if "database" in present:
        if m.get("pg_dump_major") is None:
            out["not_verified"].append("archive readability: the manifest records no pg_dump version, so a "
                                       "compatible pg_restore cannot be selected")
            out["not_verified_codes"].append("no-pg-dump-version")
        else:
            try:
                tool, major = select_list_tool(m, pg_restore)
                out["pg_restore"] = {"major": major, "pg_dump_major": m["pg_dump_major"]}
            except IncompatibleTools as exc:
                out["errors"].append(str(exc))
    # The database dump: decrypt privately, checksum, list with pg_restore.
    if "database" in present and not out["errors"]:
        f, a = present["database"]
        try:
            with private_decrypt(f, passphrase_file, work_root=work_root, timeout=timeout) as (plain, sha, _n):
                if sha != a["sha256_plain"]:
                    out["errors"].append(f"{f.name}: decrypted SHA-256 does not match the manifest")
                else:
                    out["checks"].append(f"{f.name}: decrypts to the recorded clear-text SHA-256")
                    if tool:
                        out["toc_entries"] = archive_toc_entries(plain, tool, timeout=timeout)
                        rec = m.get("toc_entries")
                        if _is_int(rec) and rec != out["toc_entries"]:
                            out["errors"].append(f"{f.name}: pg_restore lists {out['toc_entries']} entries, the "
                                                 f"manifest records {rec}")
                        else:
                            out["checks"].append(f"{f.name}: pg_restore {out['pg_restore']['major']} lists "
                                                 f"{out['toc_entries']} archive entries")
                    if keep_dump_as is not None and tool and not out["errors"] and not out["not_verified"]:
                        os.replace(plain, keep_dump_as)
        except RuntimeError as exc:
            out["errors"].append(f"{f.name}: {exc}")
    # The media archive (never merged into the database path when the set has none).
    if "media" in present and not out["errors"]:
        f, a = present["media"]
        if a.get("format") == MEDIA_ARCHIVE_FORMAT:
            MA = _media()
            try:
                r = MA.verify_encrypted(f, a, _gpg_decrypt_cmd(f, passphrase_file), binding=MA.binding_for(m),
                                        keep_as=keep_media_as if not out["not_verified"] else None,
                                        work_root=work_root, timeout=timeout)
                out["media"] = r
                out["media_files"] = r["files"]
                out["checks"].append(f"{f.name}: decrypts to the recorded clear-text SHA-256; {r['files']} file(s), "
                                     f"{r['dirs']} dir(s), {r['content_bytes']} bytes, every member validated and "
                                     f"its SHA-256 matched against the authenticated inventory of this set")
            except (MA.MediaError, OSError) as exc:
                out["errors"].append(f"{f.name}: {exc}")
                out["media"] = {"state": FAILED}
        else:
            try:
                out.update(_verify_media(f, a, passphrase_file, timeout))
                out["media"] = {"state": "archive-only", "files": out["media_files"]}
                out["checks"].append(f"{f.name}: decrypts to the recorded clear-text SHA-256, a gzip tar of "
                                     f"{out['media_files']} file(s)")
                out["not_verified"].append("per-file media content: a legacy media archive (no authenticated "
                                           "inventory) — the archive checksum and structure only")
                out["not_verified_codes"].append("legacy-media")
            except RuntimeError as exc:
                out["errors"].append(f"{f.name}: {exc}")
                out["media"] = {"state": FAILED}
    return done()


def _verify_media(f: Path, a: dict, passphrase_file: str, timeout: float) -> dict:
    import tarfile as _tar
    proc = subprocess.Popen(_gpg_decrypt_cmd(f, passphrase_file), stdout=subprocess.PIPE,  # nosec B603, B607  # argv list from _gpg_decrypt_cmd (literal gpg options + two paths), no shell; gpg is the operator's PATH gpg
                            stderr=subprocess.PIPE, start_new_session=True)
    dog = _Watchdog(proc, timeout)
    reader = _HashingReader(proc.stdout)
    files, bad = 0, None
    try:
        try:
            with _tar.open(fileobj=reader, mode="r|gz") as tf:
                for member in tf:
                    if member.name.startswith("/") or ".." in Path(member.name).parts:
                        bad = "contains an absolute or traversing member name"
                    if member.isfile():
                        files += 1
        except (_tar.TarError, EOFError, OSError, ValueError) as exc:
            bad = f"is not a readable gzip tar archive ({type(exc).__name__})"
        reader.drain()
        err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
        rc = proc.wait()
    finally:
        dog.cancel()
        if proc.poll() is None:
            _kill_group(proc)
            proc.wait()
    if dog.fired:
        raise RuntimeError(f"decrypting timed out after {timeout:.0f}s")
    if rc != 0:
        raise RuntimeError(f"gpg failed to decrypt (wrong passphrase or damaged file): {err.strip()[-300:]}")
    if reader.h.hexdigest() != a["sha256_plain"]:
        raise RuntimeError("decrypted SHA-256 does not match the manifest")
    if bad:
        raise RuntimeError(f"the media archive {bad}")
    if "files" in a and files != a["files"]:
        raise RuntimeError(f"the media archive holds {files} file(s), the manifest records {a['files']}")
    return {"media_files": files}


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


def _media_references(cur):
    """media_refs.Tally of every uploaded-media reference, read through the CURRENT transaction (the
    dump's snapshot). Only the columns whose table exists in this database are read."""
    from PE.ops.backup import media_refs as MR
    cur.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r','p')")
    tables = {r[0] for r in cur.fetchall()}

    def rows(col):
        cur.execute(MR.select_sql(col))
        while True:
            batch = cur.fetchmany(5000)
            if not batch:
                return
            yield from batch
    return MR.collect(rows, tables)


def snapshot_and_dump(url: str, dump: Path, *, media_refs: bool = False) -> dict:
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
        refs = _media_references(cur) if media_refs else None      # in the SAME snapshot as the dump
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
            "toc_entries": sum(1 for line in toc.splitlines() if line and not line.startswith(";")),
            **({"_media_refs": refs} if media_refs else {})}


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
            if manifest_errors(man):
                continue                         # a malformed manifest never counts as a recovery copy
            files = [(man["file"], man["bytes"])] + (
                [(man["media"]["file"], man["media"].get("bytes"))] if man.get("media") else [])
            # the same artifact rules as verify_set: plain names, regular files, no symlinks, inside dest
            if all((b is None or safe_artifact(dest, f).stat().st_size == b) and safe_artifact(dest, f)
                   for f, b in files):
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


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _backup_media(a, stem: str, pf: str, db_sha_plain: str, refs, written: list) -> dict:
    """The media artifact of the set `stem` (see the module docstring, step 4). Raises on any
    source change, unsupported entry, encryption failure or reference inconsistency."""
    from PE.ops.backup import media_refs as MR
    src = Path(os.path.realpath(a.media))
    if not src.is_dir():
        raise RuntimeError(f"--media {a.media}: not a directory")
    menc = a.dest / f"{stem}{MEDIA_SUFFIX}"
    written.append(menc)                             # removed again if anything below fails
    t0 = time.monotonic()
    MA = _media()
    res = MA.write_encrypted_archive(
        src, menc, ["gpg", *MEDIA_GPG_ARGS, "--passphrase-file", pf, "--output", str(menc)],
        binding={"set_id": stem, "service": a.service, "database_sha256_plain": db_sha_plain},
        compress_level=a.media_compress_level)
    media = {"file": menc.name, **res["summary"], "sha256": sha256(menc), "bytes": menc.stat().st_size,
             "media_seconds": round(time.monotonic() - t0, 3), "source_dir": str(src),
             "encryption": "gpg AES256, S2K SHA512 iterated, gpg compression off"}
    if refs is None:
        media["reference_check"] = {"state": "not applicable", "reason": f"{a.service} stores no uploaded-media "
                                    "references in its database"}
    else:
        rc = MR.against_inventory(refs, res["inventory"])
        bad = rc["missing"] or rc["size_mismatch"] or rc["path_escapes"] or rc["size_conflicts"]
        media["reference_check"] = {"state": "failed" if bad else "passed", **rc}
        if bad:
            raise RuntimeError(
                f"the database snapshot and the media archive are not one recovery point: {rc['missing']} "
                f"referenced file(s) missing from the archive, {rc['size_mismatch']} with another size, "
                f"{rc['path_escapes']} reference(s) escaping the media root (e.g. {rc['examples'][:3]}); "
                "quiesce uploads and deletions (ops/RUNBOOKS.md, 'Consistent database + media backup') and retry")
    return media


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--service", choices=("weespas", "commerce", "twin"))
    ap.add_argument("--dest", type=Path)
    ap.add_argument("--url-env", default="BACKUP_DATABASE_URL")
    ap.add_argument("--passphrase-file-env", default="BACKUP_PASSPHRASE_FILE")
    ap.add_argument("--media", type=Path, help="also archive this directory (uploaded media: UPLOAD_DIR)")
    ap.add_argument("--media-compress-level", type=int, choices=range(0, 10), default=MEDIA_DEFAULT_COMPRESS_LEVEL,
                    metavar="0-9", help="gzip level of the media archive (default %(default)s: media is "
                                        "already compressed; see ops/README.md)")
    ap.add_argument("--keep-days", type=float, default=3.0)
    ap.add_argument("--keep-min", type=_positive_int, default=3)
    ap.add_argument("--require-offsite", action="store_true",
                    help="an unconfigured BACKUP_OFFSITE_CMD makes the run FAIL (production: set it)")
    ap.add_argument("--verify-manifest", type=Path,
                    help="verify an existing backup set against its manifest and exit: 0 verified (checksums, "
                         "decryption, pg_restore --list), 3 incomplete (no BACKUP_PASSPHRASE_FILE), 1 failed")
    a = ap.parse_args(argv)

    if a.verify_manifest:
        # Exit status: 0 = VERIFIED (complete), 1 = FAILED, 3 = INCOMPLETE (e.g. no passphrase: only the
        # ciphertext checksums were checked — never reported as verified).
        pf = os.environ.get(a.passphrase_file_env, "") or None
        try:
            if pf:
                check_passphrase_file(pf)
            res = verify_set(a.verify_manifest, pf)
        except RuntimeError as exc:
            res = {"manifest": a.verify_manifest.name, "state": FAILED, "ok": False, "complete": False,
                   "checks": [], "errors": [str(exc)], "not_verified": []}
        res["decryption_checked"] = bool(pf) and res["state"] != FAILED
        print(json.dumps(res, indent=2))
        return {VERIFIED: 0, INCOMPLETE: 3}.get(res["state"], 1)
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
            want_refs = bool(a.media) and a.service == "weespas"
            meta = snapshot_and_dump(url, clear, media_refs=want_refs)
            refs = meta.pop("_media_refs", None)
            enc = a.dest / f"{stem}.dump.gpg"
            plain_sha = sha256(clear)
            plain_size = clear.stat().st_size
            t0 = time.monotonic()
            encrypt(clear, enc, pf)
            written.append(enc)
            enc_s = time.monotonic() - t0
            clear.unlink()                                   # no clear text survives a successful run
            files = [enc]
            media = None
            if a.media:
                media = _backup_media(a, stem, pf, plain_sha, refs, written)
                files.append(a.dest / media["file"])
            manifest = {**meta, "manifest_version": MANIFEST_VERSION, "set_id": stem, "service": a.service,
                        "file": enc.name, "format": "pg_dump custom + gpg AES256",
                        "sha256_plain": plain_sha, "sha256": sha256(enc), "bytes_plain": plain_size,
                        "bytes": enc.stat().st_size, "encrypt_seconds": round(enc_s, 3),
                        "decrypt_verified": False, "archive_verified": False, "media": media,
                        "created_at": datetime.now(timezone.utc).isoformat()}
            # The manifest is published ONLY after the set it describes verified completely: until then
            # it exists under a hidden name that no reader (verify, retention, drill, probe) treats as a
            # set, so a crash or failure can never leave an apparently complete, unverified manifest.
            mpath = a.dest / f"{stem}.manifest.json"
            pending = a.dest / f".{stem}.manifest.json.pending"
            written.append(pending)
            pending.write_text(json.dumps(manifest, indent=2, default=str))
            # COMPLETE verification of the set as written, re-read from disk exactly as a restore would:
            # artifacts, sizes, both checksums, decryption, and pg_restore --list of the decrypted dump
            # (in a private temporary directory, removed afterwards); the media archive member by member
            # against its inventory. Anything less is a failed run.
            t0 = time.monotonic()
            check = verify_set(pending, pf)
            verify_s = time.monotonic() - t0
            if not check["complete"]:
                raise RuntimeError(f"the written backup set is {check['state']}: "
                                   + "; ".join(check["errors"] + check["not_verified"]))
            manifest.update({"decrypt_verified": True, "archive_verified": True,
                             "verify_seconds": round(verify_s, 3),
                             "verified_with_pg_restore_major": check["pg_restore"]["major"]})
            if media is not None:
                manifest["media"]["verified"] = check["media"]["state"]
            pending.write_text(json.dumps(manifest, indent=2, default=str))
            for f in files + [pending]:
                _fsync(f)
            pending.replace(mpath)
            written.append(mpath)
            _fsync(a.dest)
        finally:
            os.umask(old_umask)
        status["local"] = "ok"
        status.update({"file": enc.name, "manifest": mpath.name, "recovery_point": meta["recovery_point"],
                       "recovery_point_epoch": meta["recovery_point_epoch"], "bytes": manifest["bytes"],
                       "dump_seconds": meta["dump_seconds"], "encrypt_seconds": manifest["encrypt_seconds"],
                       "verify_seconds": manifest["verify_seconds"]})
        if media is not None:
            status.update({"media_file": media["file"], "media_files": media["files"],
                           "media_content_bytes": media["content_bytes"], "media_seconds": media["media_seconds"]})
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
