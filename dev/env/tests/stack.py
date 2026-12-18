"""A DISPOSABLE PostgreSQL cluster per test, and the helpers that run the dev/env tools against it.

initdb into a private temp directory, loopback only, a free port, trust authentication, superuser `pe` — removed on
exit. Nothing here can reach a standing database: a cluster on port 5432 / 5433 is refused, and the tools are given
their configuration through a dev.env FILE written into the test's temp directory (PE_DEV_ENV_FILE), with every
database variable removed from the inherited environment.
"""
from __future__ import annotations

import glob
import hashlib
import os
import shutil
import socket
import subprocess  # nosec B404 — PostgreSQL's own binaries and this checkout's tools, list argv
import sys
import tempfile
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

REPO = Path(__file__).resolve().parents[3]
VENVS = REPO / ".ci-work" / "venvs"
OWNER_BACKUP_DIR = Path(os.environ.get("PE_ENV_OWNER_BACKUP_DIR", ""))
SCRUB_PREFIXES = ("PE_", "DATABASE_", "ALEMBIC_", "COMMERCE_", "TWIN_", "APP_ENV", "PG", "WEESPAS_", "SECRET_KEY")
KEEP = ("PE_CI_GUARD", "PE_REPO_ROOT", "PE_SKIP_ALLOWLIST")


def python(service: str) -> str:
    return str(VENVS / service / "bin" / "python")


def import_root() -> str:
    import PE
    return str(Path(list(PE.__path__)[0]).parent)


def pg_bin() -> Path:
    found = shutil.which("pg_ctl")
    if not found:
        all_ = sorted(glob.glob("/usr/lib/postgresql/*/bin/pg_ctl"))
        found = all_[-1] if all_ else None
    assert found, "PostgreSQL server binaries are required (ci/install-system-deps.sh)"
    return Path(found).parent


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def clean_env(**extra) -> dict:
    env = {k: v for k, v in os.environ.items() if k in KEEP or not k.startswith(SCRUB_PREFIXES)}
    env.update({"PYTHONPATH": import_root() + os.pathsep + str(REPO / "ci"), "PYTHONDONTWRITEBYTECODE": "1",
                "PGPASSFILE": "/nonexistent-pgpass"})
    env.update(extra)
    return env


class Cluster:
    def __init__(self, clone_of: "Cluster | None" = None):
        """A new, empty cluster — or (clone_of: a STOPPED cluster) a private copy of its data directory and key
        files on another port: a ready environment in seconds instead of a full install per test."""
        self.bin = pg_bin()
        self.dir = Path(tempfile.mkdtemp(prefix="pee"))              # short: the socket path limit is ~107 bytes
        self.port = free_port()
        assert self.port not in (5432, 5433)
        self.env_file = self.dir / "dev.env"
        if clone_of is not None:
            shutil.copytree(clone_of.dir / "data", self.dir / "data")
            for f in clone_of.dir.glob("*.pem"):
                shutil.copy2(f, self.dir / f.name)
            (self.dir / "data" / "postmaster.pid").unlink(missing_ok=True)
        else:
            r = subprocess.run([str(self.bin / "initdb"), "-D", str(self.dir / "data"), "-U", "pe", "--auth=trust",  # nosec B603
                                "-E", "UTF8", "--locale=C"], capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
        self.start()

    def start(self) -> None:
        r = subprocess.run([str(self.bin / "pg_ctl"), "-D", str(self.dir / "data"), "-w", "-l",  # nosec B603
                            str(self.dir / "server.log"), "-o",
                            f"-p {self.port} -c listen_addresses=127.0.0.1 -k {self.dir} -c fsync=off "
                            "-c max_connections=100", "start"], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr

    def stop(self, mode: str = "immediate") -> None:
        subprocess.run([str(self.bin / "pg_ctl"), "-D", str(self.dir / "data"), "-m", mode, "-w", "stop"],  # nosec B603
                       capture_output=True)

    def destroy(self) -> None:
        self.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def url(self, role: str, db: str) -> str:
        return f"postgresql+psycopg2://{role}@127.0.0.1:{self.port}/{db}"

    def sql(self, db: str, *statements: str, role: str = "pe", autocommit: bool = False):
        eng = create_engine(self.url(role, db), poolclass=NullPool)
        try:
            with (eng.connect().execution_options(isolation_level="AUTOCOMMIT") if autocommit else eng.begin()) as c:
                out = None
                for st in statements:
                    res = c.execute(text(st))
                    out = res.fetchall() if res.returns_rows else None
                return out
        finally:
            eng.dispose()

    def scalar(self, db: str, statement: str, role: str = "pe"):
        rows = self.sql(db, statement, role=role)
        return rows[0][0] if rows else None

    def databases(self) -> list[str]:
        return [r[0] for r in self.sql("postgres", "SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY 1")]

    def roles(self) -> list[str]:
        return [r[0] for r in self.sql("postgres", "SELECT rolname FROM pg_roles WHERE rolname !~ '^pg_' ORDER BY 1")]

    def createdb(self, name: str) -> None:
        self.sql("postgres", f'CREATE DATABASE "{name}"', autocommit=True)

    # ---- configuration of the tools: a dev.env FILE -------------------------------------------------------------
    def write_env(self, *, admin: bool = True, migration: bool = True, runtime: bool = True, extra: dict | None = None,
                  names: dict | None = None, migration_roles: dict | None = None) -> Path:
        names = names or {"weespas": "weespas", "commerce": "commerce", "twin": "twin"}
        mig = {"weespas": "weespas_migrator", "commerce": "commerce_migrator", "twin": "twin_migrator",
               **(migration_roles or {})}
        lines = ["# written by dev/env/tests/stack.py — a DISPOSABLE cluster", "PE_WEESPAS_APP_ENV=development",
                 "PE_WEESPAS_SECRET_KEY=" + "t" * 64]
        if runtime:
            lines += [f"PE_WEESPAS_DATABASE_URL={self.url('weespas_app', names['weespas'])}",
                      f"PE_COMMERCE_DATABASE_URL={self.url('commerce_app', names['commerce'])}",
                      f"PE_TWIN_API_DATABASE_URL={self.url('twin_api', names['twin'])}"]
        if migration:
            lines += [f"PE_WEESPAS_MIGRATION_DATABASE_URL={self.url(mig['weespas'], names['weespas'])}",
                      f"PE_COMMERCE_MIGRATION_DATABASE_URL={self.url(mig['commerce'], names['commerce'])}",
                      f"PE_TWIN_MIGRATION_DATABASE_URL={self.url(mig['twin'], names['twin'])}"]
        if admin:
            lines.append(f"PE_DEV_DB_ADMIN_URL=postgresql://pe@127.0.0.1:{self.port}/postgres")
        for k, v in (extra or {}).items():
            lines.append(f"{k}={v}")
        self.env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.env_file

    def keys(self) -> dict:
        """THROWAWAY development issuer keys (public halves registered by the upgrade) — dev.env lines."""
        out = {}
        for stem, kid in (("PE_DEV_AUTHORITY_DB_ASSERTION", "test-authority-1"),
                          ("PE_DEV_WEESPAS_API_DB_ASSERTION", "test-weespas-api-1")):
            priv, pub = self.dir / f"{kid}.pem", self.dir / f"{kid}.pub.pem"
            if not pub.exists():
                r = subprocess.run([python("weespas"), "-m", "PE.ops.db.assertion_keys", "generate", "--bits", "2048",  # nosec B603
                                    "--private", str(priv), "--public", str(pub)], env=clean_env(),
                                   capture_output=True, text=True)
                assert r.returncode == 0, r.stdout + r.stderr
            out[f"{stem}_PUBLIC_KEY"] = str(pub)
            out[f"{stem}_KID"] = kid
        return out

    # ---- the tools ------------------------------------------------------------------------------------------------
    def tool(self, *args: str, env: dict | None = None, timeout: int = 900) -> subprocess.CompletedProcess:
        e = clean_env(PE_DEV_ENV_FILE=str(self.env_file))
        e.update(env or {})
        return subprocess.run([python("twin"), "-m", "PE.dev.env", *args], env=e, capture_output=True, text=True,  # nosec B603
                              timeout=timeout, cwd=str(self.dir))

    def run(self, service: str, argv: list[str], env: dict, cwd: str | None = None,
            timeout: int = 600) -> subprocess.CompletedProcess:
        return subprocess.run([python(service), *argv], env=clean_env(**env), capture_output=True, text=True,  # nosec B603
                              timeout=timeout, cwd=cwd or str(self.dir))

    def provision(self, service: str, db: str, *, findings_ok: bool = False) -> None:
        """findings_ok: a database whose schema is not at this release yet (a legacy one) — provisioning succeeds
        and its audit lists what the migration will add (exit 1)."""
        r = self.run(service, ["-m", "PE.ops.db", "provision", "--service", service, "--database", db],
                     {"PE_DB_ADMIN_URL": f"postgresql://pe@127.0.0.1:{self.port}/{db}"})
        assert r.returncode in ((0, 1) if findings_ok else (0,)), r.stdout + r.stderr
        assert f"provisioned database {db}" in r.stdout, r.stdout + r.stderr

    def weespas_startup_verify(self, db: str = "weespas") -> subprocess.CompletedProcess:
        """What the Weespas API does at start-up in verify mode (weespas/main.py → schema_check.verify_database), as
        the RUNTIME role with the API's own assertion key: exit 0 + 'verify: OK', or DatabaseNotReady."""
        return self.run("weespas", ["-c", "from PE.weespas.core.database import engine\n"
                                          "from PE.weespas.core.schema_check import verify_database\n"
                                          "verify_database(engine)\nprint('verify: OK')"],
                        {"DATABASE_URL": self.url("weespas_app", db), "APP_ENV": "development",
                         "DATABASE_SCHEMA_STARTUP": "verify", "SECRET_KEY": "t" * 64,
                         "DB_ASSERTION_KEY_PATH": str(self.dir / "test-weespas-api-1.pem"),
                         "DB_ASSERTION_KID": "test-weespas-api-1", "DB_ASSERTION_ISSUER": "weespas-api"},
                        cwd=str(REPO / "weespas"))

    # ---- "nothing changed" ------------------------------------------------------------------------------------------
    def fingerprint(self) -> dict:
        """SHA-256 of every PE database's schema (pg_dump --schema-only) and of the cluster's roles — what a re-run,
        a dry run or a refused run must leave identical — plus the migration bookkeeping rows."""
        out = {}
        for db in self.databases():
            if db == "postgres":
                continue
            r = subprocess.run([str(self.bin / "pg_dump"), "-h", "127.0.0.1", "-p", str(self.port), "-U", "pe",  # nosec B603
                                "--schema-only", "-d", db], capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
            out[f"schema:{db}"] = hashlib.sha256(_stable(r.stdout).encode()).hexdigest()
            for table in ("alembic_version", "twin_schema_migrations"):
                if self.scalar(db, f"SELECT to_regclass('public.{table}') IS NOT NULL"):
                    out[f"{table}:{db}"] = str(self.sql(db, f"SELECT * FROM {table} ORDER BY 1"))  # nosec B608 — fixed names
            out[f"comment:{db}"] = self.scalar(
                "postgres", f"SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = '{db}'")  # nosec B608
        r = subprocess.run([str(self.bin / "pg_dumpall"), "-h", "127.0.0.1", "-p", str(self.port), "-U", "pe",  # nosec B603
                            "--roles-only"], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        out["roles"] = hashlib.sha256(_stable(r.stdout).encode()).hexdigest()
        return out


def _stable(dump: str) -> str:
    """A dump without what differs between two dumps of the SAME database: the random `\\restrict` token pg_dump
    writes since the 2025-08 minor releases."""
    return "\n".join(ln for ln in dump.splitlines() if not ln.startswith(("\\restrict", "\\unrestrict")))


def show(r: subprocess.CompletedProcess) -> str:
    return f"exit {r.returncode}\n--- stdout\n{r.stdout[-6000:]}\n--- stderr\n{r.stderr[-3000:]}"


if __name__ == "__main__":                                            # pragma: no cover
    sys.exit(0)
