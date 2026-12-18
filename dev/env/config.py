"""Configuration of the development-environment tools: read from the process environment and PE/dev/dev.env (the
file every launcher sources; git-ignored). The environment wins. Values are never printed — `describe()` shows the
role, host, port and database of a URL and whether a password is present, nothing else.

Variables (PE/dev/env/env.example lists them with examples):

  runtime credentials — what the launchers already use, enough for `doctor`
    PE_WEESPAS_DATABASE_URL      weespas_app      PE_COMMERCE_DATABASE_URL   commerce_app
    PE_TWIN_API_DATABASE_URL     twin_api
  migration credentials — needed by `upgrade`
    PE_WEESPAS_MIGRATION_DATABASE_URL   weespas_migrator      PE_COMMERCE_MIGRATION_DATABASE_URL   commerce_migrator
    PE_TWIN_MIGRATION_DATABASE_URL      twin_migrator
  provisioning (optional; a SUPERUSER of the local cluster — only used when roles / extensions / the assertion
  verifier are missing, or a database does not exist yet)
    PE_DEV_DB_ADMIN_URL
  the tap (development ↔ production) — the services' own settings; `upgrade` refuses anything but development / test
    PE_WEESPAS_APP_ENV (APP_ENV)   COMMERCE_ENV   TWIN_ENV
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

from sqlalchemy.engine import make_url

PE_ROOT = Path(__file__).resolve().parents[2]
SERVICES = ("twin", "commerce", "weespas")          # the order `upgrade` works in
RUNTIME_ENV = {"weespas": "PE_WEESPAS_DATABASE_URL", "commerce": "PE_COMMERCE_DATABASE_URL",
               "twin": "PE_TWIN_API_DATABASE_URL"}
MIGRATION_ENV = {"weespas": "PE_WEESPAS_MIGRATION_DATABASE_URL", "commerce": "PE_COMMERCE_MIGRATION_DATABASE_URL",
                 "twin": "PE_TWIN_MIGRATION_DATABASE_URL"}
ADMIN_ENV = "PE_DEV_DB_ADMIN_URL"
RUNTIME_ROLE = {"weespas": "weespas_app", "commerce": "commerce_app", "twin": "twin_api"}
MIGRATOR_ROLE = {"weespas": "weespas_migrator", "commerce": "commerce_migrator", "twin": "twin_migrator"}
VENV_ENV = {"weespas": "WEESPAS_VENV", "commerce": "COMMERCE_VENV", "twin": "TWIN_VENV"}
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


class ConfigError(RuntimeError):
    """A usage / configuration problem (exit 2). The message says what to set."""


class Refused(RuntimeError):
    """A safety gate (exit 3): a production setting, a non-local server. Nothing was done."""


def parse_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines of a dev.env file. Parsed, never executed: no substitution, no command runs."""
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        m = _LINE.match(raw)
        if not m or raw.lstrip().startswith("#"):
            continue
        value = m.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        out[m.group(1)] = value
    return out


def describe(url: Optional[str]) -> str:
    """role@host:port/database (+ whether a password is in the URL) — never the password."""
    if not url:
        return "(not set)"
    try:
        u = make_url(url)
    except Exception:                                                # noqa: BLE001
        return "(not a valid URL)"
    host = u.host or (u.query.get("host") if u.query else None) or "local-socket"
    return (f"{u.username or '?'}@{host}:{u.port or (u.query.get('port') if u.query else None) or 5432}/"
            f"{u.database or '?'}" + (" [password in URL]" if u.password else " [password: ~/.pgpass / trust]"))


def with_database(url: str, database: str) -> str:
    return make_url(url).set(database=database).render_as_string(hide_password=False)


def _is_local(url: str) -> bool:
    u = make_url(url)
    host = u.host or ""
    if not host:                                     # a unix socket (host=/var/run/postgresql in the query)
        return True
    return host in _LOOPBACK or host.startswith("/")


@dataclass
class Service:
    name: str
    runtime_url: Optional[str] = None
    migration_url: Optional[str] = None
    runtime_from: str = ""                           # the variable (or "default …") the runtime URL came from
    python: Optional[Path] = None

    @property
    def database(self) -> Optional[str]:
        for url in (self.migration_url, self.runtime_url):
            if url:
                try:
                    return make_url(url).database
                except Exception:                                    # noqa: BLE001
                    return None
        return None


@dataclass
class Config:
    values: dict[str, str]
    services: dict[str, Service]
    admin_url: Optional[str]
    env_file: Path
    env_file_present: bool
    taps: dict[str, str] = field(default_factory=dict)

    def get(self, key: str, default: str = "") -> str:
        return self.values.get(key, default)


def _python_for(service: str, values: Mapping[str, str]) -> Optional[Path]:
    """The service's interpreter, the launchers' rule (dev/lib.sh): <SERVICE>_VENV (a bin/ directory), the service's
    own .venv, the lock-built CI environment .ci-work/venvs/<service>."""
    own = {"weespas": PE_ROOT / "weespas/.venv/bin", "commerce": PE_ROOT / "commerce/.venv/bin",
           "twin": PE_ROOT / "twin/.venv/bin"}[service]
    for cand in (values.get(VENV_ENV[service]) or None, own, PE_ROOT / ".ci-work/venvs" / service / "bin"):
        if cand and (Path(cand) / "python").exists():
            return Path(cand) / "python"
    return None


def load(environ: Optional[Mapping[str, str]] = None, *, env_file: Optional[Path] = None,
         default_server: Optional[str] = None) -> Config:
    """`default_server` ("HOST:PORT", doctor only): a service whose runtime URL is not configured is tried as its
    conventional runtime role and database name on that server (password from ~/.pgpass)."""
    environ = os.environ if environ is None else environ
    env_file = Path(environ.get("PE_DEV_ENV_FILE") or env_file or PE_ROOT / "dev" / "dev.env")
    values = {**parse_env_file(env_file), **{k: v for k, v in environ.items() if v != ""}}
    # A service's own .env (weespas/.env, commerce/.env) is read by the service itself and WINS over dev.env in the
    # launchers (dev/lib.sh): its DATABASE_URL and its tap are therefore what the running service uses.
    own = {"weespas": parse_env_file(PE_ROOT / "weespas" / ".env"),
           "commerce": parse_env_file(PE_ROOT / "commerce" / ".env"), "twin": {}}
    services: dict[str, Service] = {}
    for name in SERVICES:
        svc = Service(name, python=_python_for(name, values))
        svc.runtime_url = values.get(RUNTIME_ENV[name]) or None
        svc.runtime_from = RUNTIME_ENV[name] if svc.runtime_url else ""
        if own[name].get("DATABASE_URL", "").startswith("postgresql"):
            svc.runtime_url, svc.runtime_from = own[name]["DATABASE_URL"], f"{name}/.env DATABASE_URL"
        if not svc.runtime_url and default_server:
            svc.runtime_url = f"postgresql+psycopg2://{RUNTIME_ROLE[name]}@{default_server}/{name}"
            svc.runtime_from = f"default ({RUNTIME_ENV[name]} is not set)"
        svc.migration_url = values.get(MIGRATION_ENV[name]) or None
        services[name] = svc
    taps = {"weespas": (environ.get("APP_ENV") or own["weespas"].get("APP_ENV") or values.get("PE_WEESPAS_APP_ENV")
                        or "").strip().lower(),
            "commerce": (environ.get("COMMERCE_ENV") or own["commerce"].get("COMMERCE_ENV")
                         or values.get("COMMERCE_ENV") or "").strip().lower(),
            "twin": (values.get("TWIN_ENV") or "").strip().lower()}
    return Config(values=values, services=services, admin_url=values.get(ADMIN_ENV) or None, env_file=env_file,
                  env_file_present=env_file.is_file(), taps=taps)


def refuse_production(cfg: Config) -> None:
    """`upgrade` is a LOCAL DEVELOPMENT tool: it refuses a production tap and a server that is not this machine.
    (Production: ops/README.md §2 — separate hosts, separate credentials, a backup first.)"""
    bad = [f"{svc} tap = {tap!r}" for svc, tap in cfg.taps.items()
           if tap and tap not in ("development", "dev", "test", "local")]
    if bad:
        raise Refused("this tool only runs on the DEVELOPMENT tap, and the configuration says: " + "; ".join(bad)
                      + ". A production database is migrated with the procedure of PE/ops/README.md §2 (backup "
                      "first, the migration job's own credential), never with dev/env.")
    for name, svc in cfg.services.items():
        for label, url in (("runtime", svc.runtime_url), ("migration", svc.migration_url)):
            if url and not _is_local(url):
                raise Refused(f"the {name} {label} URL points at {describe(url).split('/')[0]}, which is not this "
                              "machine: dev/env only works on a local development cluster (loopback or a unix "
                              "socket).")
    if cfg.admin_url and not _is_local(cfg.admin_url):
        raise Refused(f"{ADMIN_ENV} is not a loopback / unix-socket address: refusing")


_ALIAS: Optional[tempfile.TemporaryDirectory] = None


def import_root() -> Path:
    """The directory to put on PYTHONPATH so that `import PE.…` resolves to THIS checkout, whatever it is called."""
    global _ALIAS
    if PE_ROOT.name == "PE":
        return PE_ROOT.parent
    if _ALIAS is None:
        _ALIAS = tempfile.TemporaryDirectory(prefix="pe-env-")
        os.symlink(PE_ROOT, Path(_ALIAS.name) / "PE")
    return Path(_ALIAS.name)


def child_env(cfg: Config, extra: Mapping[str, str]) -> dict[str, str]:
    """The environment of a child process: this process's, minus every database URL / tap variable that a service
    would read by accident, plus exactly what the step needs."""
    env = {k: v for k, v in os.environ.items()
           if k not in {"DATABASE_URL", "ALEMBIC_DATABASE_URL", "ALEMBIC_SET_ROLE", "COMMERCE_MIGRATION_DATABASE_URL",
                        "COMMERCE_MIGRATION_SET_ROLE", "TWIN_MIGRATION_DATABASE_URL", "TWIN_DATABASE_URL",
                        "PE_DB_ADMIN_URL", "PE_DB_MIGRATION_URL", "AUTHORITY_DATABASE_URL"}}
    env["PYTHONPATH"] = str(import_root())
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for key in ("PGPASSFILE", "PGSSLMODE"):
        if cfg.get(key):
            env[key] = cfg.get(key)
    env.update(extra)
    return env


def python_or_die(svc: Service) -> Path:
    if svc.python is None:
        raise ConfigError(
            f"no Python environment for {svc.name}: build the locked one (PE/ci/test-backend.sh {svc.name} creates "
            f".ci-work/venvs/{svc.name}), or set {VENV_ENV[svc.name]}=/path/to/env/bin in dev/dev.env "
            "(PE/dev/README.md §2).")
    return svc.python


if __name__ == "__main__":                                            # pragma: no cover — a debugging aid
    c = load()
    for s in c.services.values():
        print(s.name, describe(s.runtime_url), describe(s.migration_url), s.python, file=sys.stderr)
