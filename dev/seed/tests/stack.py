"""A DISPOSABLE three-database stack for the seeder's tests and volume runs — built the way production builds them.

On a throwaway cluster (ci/lib.sh pe_start_pg: loopback, random port, data directory in the job's temp dir, removed on
exit) whose bootstrap superuser is used ONLY to provision:

  weespas   ops/db provision (role model WEESPAS) → ``python -m PE.weespas.scripts.db_migrate install`` (Alembic, as
            weespas_migrator SET ROLE weespas_owner); the seeder connects as ``weespas_app``
  commerce  ops/db provision (COMMERCE) → ``python -m PE.commerce.scripts.db_migrate apply`` (as commerce_migrator SET
            ROLE commerce_owner); a THROWAWAY development authority key is generated here and registered for the
            commerce-tenant / commerce-review profiles (dev/e2e/assertion_keys.py — exactly what the dev/e2e stacks
            do); the seeder connects as ``commerce_app``
  twin      ``python -m PE.ops.db provision --service twin`` → ``python -m PE.twin.migrate apply``; read as ``twin_api``;
            the development identity pathway registers as ``twin_worker`` (its policy row: ``twin_migrator``)

Each database is marked disposable (``COMMENT ON DATABASE``). Templates are built once; every test gets fresh clones.
Nothing here is ever pointed at a standing database: the cluster URL must be loopback and not port 5432 / 5433.
"""
from __future__ import annotations

import os
import subprocess  # nosec B404 — the service CLIs of this checkout, list argv
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import create_engine, text

REPO = Path(__file__).resolve().parents[3]
VENVS = REPO / ".ci-work" / "venvs"
MARKER = "pe-demo-seed:disposable"
TEST_MARKER = "pe-demo-seed:disposable:test-fixture"


def import_root() -> str:
    import PE
    return str(Path(list(PE.__path__)[0]).parent)


def python(service: str) -> str:
    return str(VENVS / service / "bin" / "python")


def _env(**extra) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PE_DEMO_SEED_", "ALEMBIC_", "DATABASE_", "COMMERCE_", "TWIN_"))}
    env.update({"PYTHONPATH": import_root(), "PYTHONDONTWRITEBYTECODE": "1"})
    env.update(extra)
    return env


def _run(cmd, env, cwd=None, timeout=900):
    r = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True, timeout=timeout)  # nosec B603
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, cmd[:4]))} failed ({r.returncode}):\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}")
    return r


@dataclass
class Cluster:
    port: int
    superuser: str = "pe"

    def url(self, db: str = "postgres", role: str | None = None) -> str:
        return f"postgresql+psycopg2://{role or self.superuser}@127.0.0.1:{self.port}/{db}"

    def admin(self, sql: str, db: str = "postgres", params=None):
        eng = create_engine(self.url(db), isolation_level="AUTOCOMMIT")
        try:
            with eng.connect() as c:
                return c.execute(text(sql), params or {}).fetchall() if sql.lstrip().upper().startswith("SELECT") \
                    else c.execute(text(sql), params or {})
        finally:
            eng.dispose()


@dataclass
class Stack:
    cluster: Cluster
    dbs: dict
    key_path: str
    kid: str
    workdir: Path
    roles: dict = field(default_factory=lambda: {"weespas": "weespas_app", "commerce": "commerce_app",
                                                 "twin": "twin_api"})

    def url(self, kind: str) -> str:
        return self.cluster.url(self.dbs[kind], self.roles[kind])

    def seeder_env(self, *, state_dir: str, allow: bool = True, password: str = "demo-seed-dev-password",
                   redis_url: str = "", **extra) -> dict:
        env = _env(PE_DEMO_SEED_WEESPAS_DATABASE_URL=self.url("weespas"),
                   PE_DEMO_SEED_COMMERCE_DATABASE_URL=self.url("commerce"),
                   PE_DEMO_SEED_TWIN_DATABASE_URL=self.url("twin"),
                   PE_DEMO_SEED_PASSWORD=password, PE_DEMO_SEED_AUTHORITY_KEY=self.key_path,
                   PE_DEMO_SEED_AUTHORITY_KID=self.kid, PE_DEMO_SEED_STATE_DIR=state_dir,
                   PE_DEMO_SEED_WEESPAS_PYTHON=python("weespas"), PE_DEMO_SEED_COMMERCE_PYTHON=python("commerce"),
                   PE_DEMO_SEED_TWIN_PYTHON=python("twin"),
                   PE_DEMO_SEED_COMMERCE_MIGRATION_DATABASE_URL=self.cluster.url(self.dbs["commerce"],
                                                                                 "commerce_migrator"),
                   PE_DEMO_SEED_COMMERCE_MIGRATION_SET_ROLE="commerce_owner",
                   # the development tap: the twin's registrar + migration credential, Commerce's references purpose
                   PE_DEMO_SEED_TWIN_WORKER_DATABASE_URL=self.cluster.url(self.dbs["twin"], "twin_worker"),
                   PE_DEMO_SEED_TWIN_MIGRATION_DATABASE_URL=self.cluster.url(self.dbs["twin"], "twin_migrator"),
                   PE_DEMO_SEED_COMMERCE_REFERENCES_DATABASE_URL=self.cluster.url(self.dbs["commerce"],
                                                                                  "commerce_references"))
        if allow:
            env["PE_DEMO_SEED_ALLOW"] = "1"
        if redis_url:
            env["PE_DEMO_SEED_REDIS_URL"] = redis_url
        env.update(extra)
        return env


def _role_models():
    from PE.ops.db import privileges as P
    return P.WEESPAS, P.COMMERCE, P.TWIN


M3_BUNDLE = Path.home() / ".local/share/pe-evidence/m9-m10-s10b4fa9/m9-core/m3-bundle/ingest-bundle.json"
M6_TILESET = Path.home() / ".local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v4-ellipsoidal-s804e651c"


def load_counties(cluster: Cluster, twin_db: str) -> dict:
    """The genuine geoBoundaries ADM1 counties into a DISPOSABLE twin, with the established loader (ingest_m3)."""
    if not M3_BUNDLE.is_file():
        raise RuntimeError(f"the accepted M3 bundle is missing: {M3_BUNDLE}")
    import time as _t
    t0 = _t.monotonic()
    _run([python("twin"), "-m", "PE.twin.ingest_m3", str(M3_BUNDLE)],
         _env(TWIN_ENV="development",
              TWIN_DATABASE_URL=cluster.url(twin_db, "twin_worker").replace("+psycopg2", "")), cwd=import_root(),
         timeout=1800)
    return {"seconds": round(_t.monotonic() - t0, 1)}


def build_templates(cluster: Cluster, workdir: Path, tag: str = "tmpl", counties: bool = True) -> Stack:
    """Provision + install the three schemas once (templates for clone()); the genuine ADM1 counties are loaded into
    the twin template (ingest_m3) unless ``counties`` is False."""
    from PE.ops.db import assertions as A
    from PE.ops.db import privileges as P
    sys.path.insert(0, str(REPO / "dev" / "e2e"))
    import assertion_keys as AK  # dev/e2e/assertion_keys.py

    workdir.mkdir(parents=True, exist_ok=True)
    dbs = {"weespas": f"sw_{tag}", "commerce": f"sc_{tag}", "twin": f"st_{tag}"}
    for kind, db in dbs.items():
        cluster.admin(f"CREATE DATABASE {db}")
        if kind != "weespas":
            cluster.admin("CREATE EXTENSION IF NOT EXISTS postgis", db)
    # weespas
    eng = create_engine(cluster.url(dbs["weespas"]))
    with eng.begin() as c:
        P.provision(c, P.WEESPAS, log=lambda *_: None)
    eng.dispose()
    _run([python("weespas"), "-m", "PE.weespas.scripts.db_migrate", "install"],
         _env(ALEMBIC_DATABASE_URL=cluster.url(dbs["weespas"], "weespas_migrator"), ALEMBIC_SET_ROLE="weespas_owner",
              DATABASE_URL=cluster.url(dbs["weespas"], "weespas_app"), APP_ENV="development",
              SECRET_KEY=uuid.uuid4().hex * 2, COOKIE_SECURE="false", LEGACY_STORE_FENCE_ON_STARTUP="false"),
         cwd=str(REPO / "weespas"))
    # commerce
    eng = create_engine(cluster.url(dbs["commerce"]))
    with eng.begin() as c:
        P.provision(c, P.COMMERCE, log=lambda *_: None)
    eng.dispose()
    _run([python("commerce"), "-m", "PE.commerce.scripts.db_migrate", "apply"],
         _env(COMMERCE_MIGRATION_DATABASE_URL=cluster.url(dbs["commerce"], "commerce_migrator"),
              COMMERCE_MIGRATION_SET_ROLE="commerce_owner",
              DATABASE_URL=cluster.url(dbs["commerce"], "commerce_app"), COMMERCE_ENV="development"),
         cwd=str(REPO / "commerce"))
    signer, public_pem = A.generate_signer(f"seed-dev-authority-{tag}", A.ISSUER_AUTHORITY)
    key_path = workdir / "dev-authority.pem"
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(signer.private_pem)
    eng = create_engine(cluster.url(dbs["commerce"]))
    with eng.begin() as c:
        AK.register(c, public_pem, AK.commerce_registrations(signer.kid))
    eng.dispose()
    # twin
    _run([python("twin"), "-m", "PE.ops.db", "provision", "--service", "twin", "--database", dbs["twin"]],
         _env(PE_DB_ADMIN_URL=cluster.url(dbs["twin"]).replace("+psycopg2", "")), cwd=import_root())
    _run([python("twin"), "-m", "PE.twin.migrate", "apply", "--database", dbs["twin"]],
         _env(TWIN_ENV="development",
              TWIN_MIGRATION_DATABASE_URL=cluster.url(dbs["twin"], "twin_migrator").replace("+psycopg2", "")),
         cwd=import_root())
    if counties:
        load_counties(cluster, dbs["twin"])
    return Stack(cluster=cluster, dbs=dbs, key_path=str(key_path), kid=signer.kid, workdir=workdir)


def _login_roles(kind: str) -> list[str]:
    W, Cm, T = _role_models()
    model = {"weespas": W, "commerce": Cm, "twin": T}[kind]
    return [r for r in model.all_roles if r not in (model.owner, model.verifier)]


def clone(tmpl: Stack, tag: str, *, marker: str = MARKER) -> Stack:
    dbs = {}
    for kind, src in tmpl.dbs.items():
        name = f"{src[:2]}_{tag}"
        owner = {"weespas": "weespas_owner", "commerce": "commerce_owner", "twin": "twin_owner"}[kind]
        tmpl.cluster.admin(f"CREATE DATABASE {name} TEMPLATE {src} OWNER {owner}")
        tmpl.cluster.admin(f"REVOKE ALL ON DATABASE {name} FROM PUBLIC")
        tmpl.cluster.admin(f"GRANT CONNECT ON DATABASE {name} TO " + ", ".join(_login_roles(kind)))
        if marker:
            tmpl.cluster.admin(f"COMMENT ON DATABASE {name} IS '{marker}'")
        dbs[kind] = name
    return Stack(cluster=tmpl.cluster, dbs=dbs, key_path=tmpl.key_path, kid=tmpl.kid, workdir=tmpl.workdir)


def drop(stack: Stack) -> None:
    for name in stack.dbs.values():
        stack.cluster.admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


TRAP_TABLES = {"weespas": ("users", "auth_sessions"),
               "commerce": ("businesses", "shops", "sellers", "memberships", "membership_invitations", "listings",
                            "shop_orders", "permission_decisions", "business_identity_events", "shop_view_events",
                            "synthetic_provenance", "dev_shop_placements", "dev_simulated_sales")}


def install_write_trap(stack: Stack) -> None:
    """Every INSERT / UPDATE / DELETE / TRUNCATE on the seeded tables raises 'PE-SEED-WRITE-TRAP' (superuser DDL on a
    disposable clone): a run that is meant to write nothing proves it by never tripping it."""
    for kind, tables in TRAP_TABLES.items():
        db = stack.dbs[kind]
        stack.cluster.admin("CREATE OR REPLACE FUNCTION pe_seed_write_trap() RETURNS trigger LANGUAGE plpgsql AS "
                            "$$ BEGIN RAISE EXCEPTION 'PE-SEED-WRITE-TRAP on %', TG_TABLE_NAME; END $$", db)
        for t in tables:
            stack.cluster.admin(f"CREATE TRIGGER pe_seed_write_trap BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE "
                                f"ON {t} FOR EACH STATEMENT EXECUTE FUNCTION pe_seed_write_trap()", db)


def table_fingerprint(stack: Stack, kind: str) -> dict:
    """Row count and an md5 of every row of the seeded tables (superuser read; RLS does not apply to it)."""
    out = {}
    for t in TRAP_TABLES[kind]:
        rows = stack.cluster.admin(f"SELECT count(*), coalesce(md5(string_agg(x::text, '|' ORDER BY x::text)), '') "
                                   f"FROM {t} x", stack.dbs[kind])
        out[t] = (rows[0][0], rows[0][1])
    return out
