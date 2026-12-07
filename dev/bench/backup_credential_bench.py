"""Backup / restore cost of the least-privilege backup credential, before vs after (dev/bench/RESULTS.md,
appendix "Backup credential hardening").

    weespas venv, from the repository root:
    python dev/bench/backup_credential_bench.py --rows 500000 --pairs 5 [--before c3493b4]

One throwaway PostgreSQL cluster (the PG_BIN / newest /usr/lib/postgresql binaries, fsync ON so the
storage path is the real one), two databases with IDENTICAL deterministic content:

  pre    provisioned and installed by the previous release's own code (`git archive <before>`,
         read-only): backup role = member of pg_read_all_data
  post   provisioned and installed by this tree: explicit SELECT grants, BYPASSRLS, no membership

Both hold the Weespas schema plus `search_logs` filled with --rows generated rows (same SQL, same
values). Then --pairs pairs, interleaved pre, post, pre, post…, each:

  backup   that release's OWN `python -m PE.ops.backup.pg_backup` as that database's backup role
           (wall time of the whole tool: credential check [post only], snapshot counts, pg_dump -Fc
           --compress=6, gpg AES-256) — and pg_dump's own seconds from the manifest
  restore  decrypt + `pg_restore --single-transaction --exit-on-error` (as superuser) into a new,
           empty database of the same cluster; timed separately
  verify   every table's row count equal to the source, and search_logs' content fingerprint
           (sum of hashtextextended(row)) equal

JSON on stdout: per run and summary (median / min / max per variant, post/pre %).
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import secrets
import shutil
import socket
import statistics
import subprocess  # nosec B404  # starts initdb / pg_ctl / the backup tools with fixed argv
import sys
import tarfile
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _pgbin() -> Path:
    if os.environ.get("PG_BIN"):
        return Path(os.environ["PG_BIN"])
    return Path(sorted(glob.glob("/usr/lib/postgresql/*/bin"))[-1])


def _sh(argv, env=None, cwd=None, timeout=7200) -> subprocess.CompletedProcess:
    r = subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True, timeout=timeout)  # nosec B603  # argv list, no shell; callers pass PG_BIN tools, sys.executable or gpg with this script's own arguments
    if r.returncode != 0:
        raise SystemExit(f"{argv[:4]} failed ({r.returncode}): {r.stdout[-1500:]} {r.stderr[-1500:]}")
    return r


def _qi(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _extract(rev: str, dest: Path) -> Path:
    git = shutil.which("git")
    if not git:
        raise SystemExit("git not found on PATH")
    if rev.startswith("-"):
        raise SystemExit(f"--before must be a revision, not an option: {rev!r}")
    (dest / "PE").mkdir(parents=True)
    tar = subprocess.run([git, "-C", str(REPO), "archive", "--format=tar", rev, "weespas", "ops"],  # nosec B603  # absolute git from shutil.which; rev (--before) is refused above when it looks like an option; no shell
                         check=True, capture_output=True).stdout
    (dest / "src.tar").write_bytes(tar)
    with tarfile.open(dest / "src.tar") as tf:
        tf.extractall(dest / "PE")  # nosec B202  # the tar is the `git archive` of this repository made just above (tree paths cannot be absolute or contain ..)
    (dest / "src.tar").unlink()
    return dest


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=500_000)
    ap.add_argument("--pairs", type=int, default=5)
    ap.add_argument("--before", default="c3493b4")
    a = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="pe-bkbench-"))
    pgbin, port = _pgbin(), _port()
    data = work / "data"
    roots = {"pre": _extract(a.before, work / "pre-root"), "post": work / "post-root"}
    roots["post"].mkdir()
    (roots["post"] / "PE").symlink_to(REPO)               # this tree, imported as PE
    su = f"postgresql://pgsu@127.0.0.1:{port}"
    pf = work / "passphrase"
    pf.write_text(secrets.token_urlsafe(32))
    pf.chmod(0o600)
    base_env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "ALEMBIC_", "BACKUP_"))}
    base_env.update({"PG_BIN": str(pgbin), "PYTHONDONTWRITEBYTECODE": "1", "APP_ENV": "production",
                     "SECRET_KEY": secrets.token_urlsafe(48), "LEGACY_STORE_FENCE_ON_STARTUP": "false"})
    psql = [str(pgbin / "psql"), "-h", "127.0.0.1", "-p", str(port), "-U", "pgsu", "-v", "ON_ERROR_STOP=1", "-qAt"]
    out: dict = {"env": {}, "runs": []}
    try:
        _sh([str(pgbin / "initdb"), "-D", str(data), "-U", "pgsu", "--auth=trust", "-E", "UTF8", "--locale=C"])
        _sh([str(pgbin / "pg_ctl"), "-D", str(data), "-w", "-l", str(work / "log"), "-o",
             f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories='' -c max_wal_size=4GB", "start"])
        for v in ("pre", "post"):
            db, prefix = f"bench_{v}", f"{v}_"
            env = {**base_env, "PYTHONPATH": str(roots[v]), "PE_DB_ADMIN_URL": f"{su}/{db}",
                   "DATABASE_URL": f"postgresql+psycopg2://{prefix}weespas_app@127.0.0.1:{port}/{db}",
                   "ALEMBIC_DATABASE_URL": f"postgresql+psycopg2://{prefix}weespas_migrator@127.0.0.1:{port}/{db}"}
            _sh([*psql, "-d", "postgres", "-c", f"CREATE DATABASE {db}"])
            _sh([sys.executable, "-m", "PE.ops.db", "provision", "--service", "weespas", "--prefix", prefix,
                 # the previous release's CLI predates the --database confirmation
                 *(["--database", db] if v == "post" else [])], env=env)
            _sh([sys.executable, "-m", "PE.weespas.scripts.db_migrate", "install", "--prefix", prefix], env=env,
                cwd=str(roots[v] / "PE" / "weespas"))
            _sh([*psql, "-d", db, "-c",
                 "INSERT INTO search_logs (id, query_text, latitude, longitude, radius_km, result_count, created_at) "  # nosec B608  # a.rows is an argparse type=int; the rest is literal
                 "SELECT md5(g::text) || g, 'apartments near ' || (g % 997) || ' ' || repeat(md5((g*7)::text), 2), "
                 "-1.29 + (g % 1000) / 100000.0, 36.82 + (g % 777) / 100000.0, (g % 25) + 1, g % 50, "
                 "timestamptz '2026-01-01 00:00:00+00' + g * interval '1 second' "
                 f"FROM generate_series(1, {a.rows}) g", "-c", "VACUUM ANALYZE search_logs"])
        sizes = {v: int(_sh([*psql, "-d", f"bench_{v}", "-c", "SELECT pg_database_size(current_database())"]).stdout)
                 for v in ("pre", "post")}
        table = int(_sh([*psql, "-d", "bench_post", "-c", "SELECT pg_total_relation_size('search_logs')"]).stdout)
        fp_sql = "SELECT count(*) || ':' || sum(hashtextextended(s::text, 0)) FROM search_logs s"
        fingerprints = {v: _sh([*psql, "-d", f"bench_{v}", "-c", fp_sql]).stdout.strip() for v in ("pre", "post")}
        if fingerprints["pre"] != fingerprints["post"]:
            raise SystemExit(f"the two databases differ: {fingerprints}")
        membership = {v: _sh([*psql, "-d", "postgres", "-c", "SELECT coalesce(string_agg(g.rolname, ','), '-') "  # nosec B608  # v is one of the literals "pre" / "post" of the loop
                                  "FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member JOIN pg_roles g "
                                  f"ON g.oid = m.roleid WHERE r.rolname = '{v}_weespas_backup'"]).stdout.strip()
                      for v in ("pre", "post")}
        out["env"] = {"server": _sh([*psql, "-d", "postgres", "-c", "SHOW server_version"]).stdout.strip(),
                      "pg_dump": _sh([str(pgbin / "pg_dump"), "--version"]).stdout.strip(),
                      "rows": a.rows, "database_bytes": sizes, "search_logs_total_bytes": table,
                      "content_fingerprint": fingerprints["post"], "backup_role_memberships": membership,
                      "before": a.before, "pairs": a.pairs, "nproc": os.cpu_count(),
                      "loadavg_start": os.getloadavg()}
        for i in range(a.pairs):
            for v in ("pre", "post"):
                db = f"bench_{v}"
                dest = work / f"bk-{v}-{i}"
                env = {**base_env, "PYTHONPATH": str(roots[v]), "BACKUP_PASSPHRASE_FILE": str(pf),
                       "BACKUP_DATABASE_URL": f"postgresql://{v}_weespas_backup@127.0.0.1:{port}/{db}"}
                t0 = time.monotonic()
                r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas",  # nosec B603  # this interpreter running the repository's backup module; dest is under this run's mkdtemp
                                    "--dest", str(dest)], env=env, capture_output=True, text=True, timeout=7200)
                backup_s = time.monotonic() - t0
                st = json.loads((dest / "latest.json").read_text())
                if r.returncode != 0 or st["status"] != "ok":
                    raise SystemExit(f"{v} backup failed: {st}")
                m = json.loads((dest / st["manifest"]).read_text())
                enc = dest / st["file"]
                clear = dest / "restore.dump"
                t0 = time.monotonic()
                _sh(["gpg", "--batch", "--yes", "--quiet", "--pinentry-mode", "loopback", "--passphrase-file", str(pf),
                     "--output", str(clear), "--decrypt", str(enc)])
                decrypt_s = time.monotonic() - t0
                rdb = f"restored_{v}_{i}"
                _sh([*psql, "-d", "postgres", "-c", f"CREATE DATABASE {rdb}"])
                t0 = time.monotonic()
                _sh([str(pgbin / "pg_restore"), "-h", "127.0.0.1", "-p", str(port), "-U", "pgsu", "--single-transaction",
                     "--exit-on-error", "--no-password", "--dbname", rdb, str(clear)])
                restore_s = time.monotonic() - t0
                fp = _sh([*psql, "-d", rdb, "-c", fp_sql]).stdout.strip()
                counts_ok = all(int(_sh([*psql, "-d", rdb, "-c", "SELECT count(*) FROM public." + _qi(t)]).stdout) == n  # nosec B608  # t (a key of the backup manifest) is quoted as an identifier by _qi
                                for t, n in m["row_counts"].items())
                run = {"pair": i + 1, "variant": v, "backup_s": round(backup_s, 3), "pg_dump_s": m["dump_seconds"],
                       "decrypt_s": round(decrypt_s, 3), "restore_s": round(restore_s, 3),
                       "artifact_bytes": enc.stat().st_size, "dump_bytes": clear.stat().st_size,
                       "backup_mib_per_s": round(sizes[v] / 2**20 / backup_s, 2),
                       "integrity": fp == fingerprints[v] and counts_ok, "loadavg": os.getloadavg()[0]}
                out["runs"].append(run)
                print(json.dumps(run), flush=True)
                _sh([*psql, "-d", "postgres", "-c", f"DROP DATABASE {rdb}"])
                shutil.rmtree(dest)
        summary = {}
        for metric in ("backup_s", "pg_dump_s", "restore_s", "backup_mib_per_s", "artifact_bytes"):
            per = {}
            for v in ("pre", "post"):
                xs = [r[metric] for r in out["runs"] if r["variant"] == v]
                per[v] = {"median": statistics.median(xs), "min": min(xs), "max": max(xs)}
            per["post_vs_pre_pct"] = round(100 * per["post"]["median"] / per["pre"]["median"], 2)
            summary[metric] = per
        summary["integrity"] = f"{sum(r['integrity'] for r in out['runs'])}/{len(out['runs'])}"
        out["summary"] = summary
        print(json.dumps(out, indent=1))
    finally:
        subprocess.run([str(pgbin / "pg_ctl"), "-D", str(data), "-m", "immediate", "stop"], capture_output=True)  # nosec B603  # pg_ctl of PG_BIN (absolute) stopping this run's own scratch cluster; no shell
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
