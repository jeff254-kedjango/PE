"""`upgrade` — ONE command that brings the local development databases to this release. Safe to re-run.

    inspect (read-only)  →  provision roles (superuser; only when needed)  →  twin: migrate apply
    →  commerce: db_migrate apply  →  weespas: install | upgrade | adopt-legacy (as detected)
    →  grants + privilege audit  →  assertion keys (when configured)  →  doctor

Each step is the service's own documented command, run in that service's Python environment with exactly the
credential the step needs (ops/README.md §2) — this module only decides the order, detects what state each database is
in, and explains what is missing. It reads credentials from the environment and PE/dev/dev.env, hands them to the child
processes through the environment (never the command line) and never prints them.

Refusals (exit 3, nothing changed): a production tap; a server that is not this machine; a database that needs the
superuser step when no superuser URL is configured; a pre-Alembic legacy Weespas database without --adopt-legacy.
"""
from __future__ import annotations

import secrets
import subprocess  # nosec B404 — runs only the project's own migration commands under the service interpreters
import time
from typing import Optional

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from PE.dev.env import EXIT_FAILED, EXIT_FINDINGS, EXIT_OK
from PE.dev.env import config as C
from PE.dev.env import doctor as D

DEVELOPMENT_MARKER = "pe-demo-seed:development"
DEVELOPMENT_MARKERS = ("pe-demo-seed:disposable", DEVELOPMENT_MARKER)
OWNER = {"weespas": "weespas_owner", "commerce": "commerce_owner", "twin": "twin_owner"}
# profile → (service, key variable stem, kid suffix). The PROJECT-OWNER decision profiles are deliberately absent: an
# Owner key is never created or registered by a tool.
KEY_PROFILES = (
    ("commerce-tenant", "commerce", "PE_DEV_AUTHORITY_DB_ASSERTION", ""),
    ("commerce-review", "commerce", "PE_DEV_AUTHORITY_DB_ASSERTION", ".review"),
    ("twin-session", "twin", "PE_DEV_AUTHORITY_DB_ASSERTION", ""),
    ("weespas-api", "weespas", "PE_DEV_WEESPAS_API_DB_ASSERTION", ""),
    ("weespas-worker", "weespas", "PE_DEV_WEESPAS_WORKER_DB_ASSERTION", ""),
)


class StepFailed(RuntimeError):
    pass


class Run:
    """Step output and bookkeeping."""

    def __init__(self, dry_run: bool):
        self.dry_run = dry_run
        self.steps: list[tuple[str, str, float]] = []           # (title, status, seconds)
        self.findings = 0

    def say(self, msg: str = "") -> None:
        print(msg, flush=True)

    def record(self, title: str, status: str, seconds: float = 0.0) -> None:
        self.steps.append((title, status, seconds))

    def command(self, title: str, svc: C.Service, argv: list[str], env: dict, cfg: C.Config, *,
                cwd=None, ok_codes=(0,), finding_codes=(1,), count_findings: bool = True) -> int:
        """Run one documented command. Its output is shown indented. rc in finding_codes = done, with findings."""
        shown = "python " + " ".join(argv)
        self.say(f"\n── {title}")
        self.say(f"   $ {shown}")
        if self.dry_run:
            self.say("   (dry run: not executed)")
            self.record(title, "WOULD RUN")
            return 0
        t0 = time.monotonic()
        r = subprocess.run([str(C.python_or_die(svc)), *argv], cwd=str(cwd or C.import_root()),  # nosec B603
                           env=C.child_env(cfg, env), capture_output=True, text=True)
        dt = time.monotonic() - t0
        for line in (r.stdout + r.stderr).splitlines():
            if line.startswith("INFO  [alembic"):
                continue
            self.say(f"   | {line}")
        if r.returncode in ok_codes:
            self.say(f"   → ok ({dt:.1f} s)")
            self.record(title, "ok", dt)
        elif r.returncode in finding_codes:
            n = sum(1 for ln in r.stdout.splitlines() if ln.startswith("FINDING"))
            if count_findings:
                self.findings += max(n, 1)
                self.say(f"   → done, with {max(n, 1)} finding(s) (exit {r.returncode}; {dt:.1f} s)")
                self.record(title, f"FINDINGS ({max(n, 1)})", dt)
            else:
                self.say(f"   → done ({dt:.1f} s); its audit lists {max(n, 1)} item(s) the schema steps below "
                         "install — re-checked by the grants step and the doctor")
                self.record(title, "ok (audit re-checked later)", dt)
        else:
            self.say(f"   → FAILED (exit {r.returncode}; {dt:.1f} s)")
            self.record(title, f"FAILED (exit {r.returncode})", dt)
            raise StepFailed(title)
        return r.returncode


def _admin_engine(url: str):
    return create_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 8,
                                                                 "application_name": "pe-dev-env-upgrade"})


def admin_facts(cfg: C.Config) -> Optional[dict]:
    """What the superuser URL reaches: is it a superuser, which databases exist. Read-only. None = not configured."""
    if not cfg.admin_url:
        return None
    eng = _admin_engine(cfg.admin_url)
    try:
        with eng.connect() as conn:
            conn.execute(text("SET default_transaction_read_only = on"))
            sup = bool(conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = session_user")).scalar())
            dbs = [r[0] for r in conn.execute(text("SELECT datname FROM pg_database WHERE NOT datistemplate"))]
            who = conn.execute(text("SELECT session_user::text")).scalar()
            conn.rollback()
        return {"superuser": sup, "databases": dbs, "user": who, "error": None}
    except SQLAlchemyError as exc:
        detail = getattr(exc, "orig", None) or exc
        return {"superuser": False, "databases": [], "user": None, "error": str(detail).strip().splitlines()[0]}
    finally:
        eng.dispose()


def create_database(cfg: C.Config, name: str) -> None:
    eng = _admin_engine(cfg.admin_url)
    try:
        with eng.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f"CREATE DATABASE {conn.dialect.identifier_preparer.quote(name)}"))
    finally:
        eng.dispose()


def _weespas_env(cfg: C.Config, svc: C.Service) -> dict:
    return {"DATABASE_URL": svc.runtime_url, "APP_ENV": "development",
            "SECRET_KEY": cfg.get("PE_WEESPAS_SECRET_KEY") or secrets.token_hex(32),
            "ALEMBIC_DATABASE_URL": svc.migration_url, "ALEMBIC_SET_ROLE": OWNER["weespas"]}


def _resolve(cfg: C.Config, names) -> None:
    """Every URL the run needs, or a ConfigError that lists the lines to add."""
    lacking = []
    for n in names:
        svc = cfg.services[n]
        if not svc.migration_url:
            lacking.append(f"  {C.MIGRATION_ENV[n]}=postgresql+psycopg2://{C.MIGRATOR_ROLE[n]}@127.0.0.1:5433/"
                           f"{svc.database or n}")
    if lacking:
        raise C.ConfigError(
            "the migration credential(s) are not configured. Add to " + str(cfg.env_file) + " (chmod 600; passwords "
            "go in ~/.pgpass as HOST:PORT:DATABASE:ROLE:PASSWORD, not in the URL):\n" + "\n".join(lacking)
            + f"\n  (template with every variable: {C.PE_ROOT}/dev/env/env.example)")
    for n in names:
        svc = cfg.services[n]
        m = make_url(svc.migration_url)
        if not svc.runtime_url:
            # The runtime role of the same database; its password comes from ~/.pgpass (never the migrator's).
            svc.runtime_url = m.set(username=C.RUNTIME_ROLE[n], password=None).render_as_string(hide_password=False)
            svc.runtime_from = f"derived from {C.MIGRATION_ENV[n]} ({C.RUNTIME_ENV[n]} is not set)"
        r = make_url(svc.runtime_url)
        if (r.host, r.port, r.database) != (m.host, m.port, m.database):
            raise C.ConfigError(f"{n}: the runtime URL ({C.describe(svc.runtime_url)}) and the migration URL "
                                f"({C.describe(svc.migration_url)}) do not name the same database")
        C.python_or_die(svc)


def _needs_admin(probe: dict) -> list[str]:
    """Why the superuser step is needed for this database ([] = it is not)."""
    if probe.get("reachable"):
        return list(probe.get("needs_provision", []))
    kind = probe.get("error", {}).get("kind")
    if kind in ("no-database", "no-role", "no-connect-privilege"):
        return [f"the migration credential cannot connect ({probe['error'].get('message')})"]
    return []


def _manual_provision(cfg: C.Config, svc: C.Service) -> str:
    u = make_url(svc.migration_url)
    return (f"  cd {C.import_root()} && PE_DB_ADMIN_URL=postgresql://<superuser>@{u.host}:{u.port}/{u.database} "
            f"{C.python_or_die(svc)} -m PE.ops.db provision --service {svc.name} --database {u.database}")


def mark_development(run: Run, cfg: C.Config, svc: C.Service) -> None:
    """COMMENT ON DATABASE … 'pe-demo-seed:development' as the owner role — the marker the development-data guards
    read (twin/identity/development.py, commerce/core/rls_development.py, dev/seed/safety.py). Refused for a twin
    database that holds real-data identity evidence."""
    title = f"{svc.name}: mark as a development database"
    eng = create_engine(svc.migration_url, poolclass=NullPool)
    try:
        with eng.begin() as conn:
            q = conn.dialect.identifier_preparer.quote
            conn.execute(text(f"SET LOCAL ROLE {q(OWNER[svc.name])}"))      # the migrator itself holds no table right
            db, marker = conn.execute(text(
                "SELECT current_database(), shobj_description(d.oid, 'pg_database') FROM pg_database d "
                "WHERE d.datname = current_database()")).one()
            if (marker or "").startswith(DEVELOPMENT_MARKERS[0]) or marker == DEVELOPMENT_MARKER:
                run.say(f"\n── {title}\n   already marked ({marker}) — nothing to do")
                run.record(title, "ok (already marked)")
                return
            if marker:
                raise C.Refused(f"database {db} carries another comment ({marker!r}); not overwriting it")
            if svc.name == "twin" and conn.execute(text(
                    "SELECT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = 'm4_run')")).scalar():
                real = conn.execute(text(
                    "SELECT (SELECT count(*) FROM m4_run WHERE evidence_class = 'real_data') + "
                    "(SELECT count(*) FROM asset WHERE kind = 'building' AND origin_class <> 'simulated')")).scalar()
                if real:
                    raise C.Refused(f"twin database {db} holds real-data identity evidence ({real} row(s)): it is "
                                    "not a development database and is never marked as one")
            run.say(f"\n── {title}\n   COMMENT ON DATABASE {db} IS '{DEVELOPMENT_MARKER}'   (as {OWNER[svc.name]})")
            if run.dry_run:
                run.say("   (dry run: not executed)")
                run.record(title, "WOULD RUN")
                conn.rollback()
                return
            conn.execute(text(f"COMMENT ON DATABASE {q(db)} IS '{DEVELOPMENT_MARKER}'"))
        run.say("   → ok")
        run.record(title, "ok")
    finally:
        eng.dispose()


def register_keys(run: Run, cfg: C.Config, names, probes: dict) -> None:
    """Register the development issuers' PUBLIC keys that are configured and not registered yet (superuser step)."""
    for profile, service, stem, suffix in KEY_PROFILES:
        if service not in names:
            continue
        pub, kid = cfg.get(f"{stem}_PUBLIC_KEY"), cfg.get(f"{stem}_KID")
        if not pub or not kid:
            continue
        kid = kid + suffix
        svc = cfg.services[service]
        have = {k.get("kid") for k in probes.get(service, {}).get("keys", {}).get("keys", [])}
        title = f"{service}: register assertion key {kid} ({profile})"
        if kid in have:
            run.say(f"\n── {title}\n   already registered — nothing to do")
            run.record(title, "ok (already registered)")
            continue
        if not cfg.admin_url:
            run.say(f"\n── {title}\n   SKIPPED: registering a key is a superuser step and {C.ADMIN_ENV} is not set")
            run.record(title, "SKIPPED (no superuser URL)")
            run.findings += 1
            continue
        run.command(title, svc, ["-m", "PE.ops.db", "assertion-key-register", "--service", service, "--database",
                                 svc.database, "--profile", profile, "--kid", kid, "--public-key", pub],
                    {"PE_DB_ADMIN_URL": C.with_database(cfg.admin_url, svc.database)}, cfg)


def main(args) -> int:
    cfg = C.load()
    C.refuse_production(cfg)
    names = [n for n in C.SERVICES if not args.only or n in args.only]
    _resolve(cfg, names)
    run = Run(args.dry_run)
    run.say("PE development environment — upgrade" + ("  (DRY RUN: nothing will be changed)" if args.dry_run else ""))
    run.say(f"  checkout   {C.PE_ROOT}   {D.checkout_head()}")
    run.say(f"  config     {cfg.env_file} " + ("(present)" if cfg.env_file_present else "(absent: process environment)"))
    for n in names:
        s = cfg.services[n]
        run.say(f"  {n:<9}  migration {C.describe(s.migration_url)}   runtime {C.describe(s.runtime_url)}")
    run.say(f"  superuser  {C.describe(cfg.admin_url) if cfg.admin_url else f'not configured ({C.ADMIN_ENV}) — only needed when roles / extensions / the verifier are missing'}")

    # ---- 1. inspect, read-only, with the migration credentials ------------------------------------------------------
    run.say("\n── inspect (read-only)")
    admin = admin_facts(cfg)
    if admin and admin["error"]:
        raise C.ConfigError(f"{C.ADMIN_ENV} does not connect: {admin['error']}")
    if admin and not admin["superuser"]:
        raise C.ConfigError(f"{C.ADMIN_ENV} connects as {admin['user']}, which is not a superuser: provisioning "
                            "creates roles and moves ownership. Give the cluster's superuser (never a service role).")
    probes = {n: D.run_probe(cfg, cfg.services[n], cfg.services[n].migration_url, as_migration=True) for n in names}
    plan: dict[str, dict] = {}
    blocked: list[str] = []
    for n in names:
        svc, p = cfg.services[n], probes[n]
        why = _needs_admin(p)
        missing_db = bool(admin) and svc.database not in admin["databases"]
        if p.get("connected"):
            raise C.ConfigError(f"{n}: connected with the migration credential, but the inspection failed: "
                                f"{p.get('error', {}).get('type', '')} {p.get('error', {}).get('message', '')}")
        if not p.get("reachable") and not why and not missing_db:
            err = p.get("error", {})
            hint = D.fixes_for(cfg, svc, {**p, "error": err}, None)[0][2] if err.get("kind") != "credential" else (
                f"put the migrator's password in ~/.pgpass (chmod 600):  {make_url(svc.migration_url).host}:"
                f"{make_url(svc.migration_url).port}:{svc.database}:{make_url(svc.migration_url).username}:<password>")
            raise C.ConfigError(f"{n}: cannot connect with the migration credential ({C.describe(svc.migration_url)}): "
                                f"{err.get('kind')}: {err.get('message')}\n  fix: {hint}")
        ident = p.get("identity", {})
        if p.get("reachable") and not ident.get("can_act_as_owner") and OWNER[n] in p.get("cluster_roles", []):
            u = make_url(svc.migration_url)
            raise C.Refused(
                f"{C.MIGRATION_ENV[n]} connects as {ident.get('user')} — "
                + {"runtime": "a RUNTIME credential", "backup": "the BACKUP credential"}.get(
                    ident.get("kind"), "a role that is not the migration credential")
                + f" — which may not act as {OWNER[n]}. Schema changes use the migration credential, never the "
                f"runtime one.\n  fix: in {cfg.env_file} set  {C.MIGRATION_ENV[n]}=postgresql+psycopg2://"
                f"{C.MIGRATOR_ROLE[n]}@{u.host}:{u.port}/{u.database}   (password: ~/.pgpass line "
                f"{u.host}:{u.port}:{u.database}:{C.MIGRATOR_ROLE[n]}:<password>)")
        do_provision = args.provision == "always" or (args.provision == "auto" and bool(why or missing_db))
        state = p.get("schema", {}).get("state") if p.get("reachable") else ("empty" if missing_db else "unknown")
        plan[n] = {"why": why, "missing_db": missing_db, "provision": do_provision, "state": state}
        ver = p.get("schema", {})
        run.say(f"   {n:<9} " + (f"schema {ver.get('version')} → this release {ver.get('expected')} [{state}]"
                                 if p.get("reachable") else f"not reachable as the migrator [{state}]")
                + (f"; database {svc.database} DOES NOT EXIST" if missing_db else "")
                + (f"; needs the superuser step: {'; '.join(why)}" if why else "; role model in place"))
        if (why or missing_db) and args.provision != "never" and not admin:
            blocked.append(n)
    if blocked:
        lines = [f"{', '.join(blocked)}: the database or its role model is missing or incomplete, and repairing that "
                 f"needs a SUPERUSER of the local cluster, which is not configured. Nothing was changed.",
                 *[f"  {n}: {'; '.join(plan[n]['why']) or 'the database does not exist'}" for n in blocked],
                 f"  either add to {cfg.env_file}:   {C.ADMIN_ENV}=postgresql://postgres@127.0.0.1:<port>/postgres"
                 "   (password in ~/.pgpass; a private trust cluster: its superuser, e.g. pe)   and run this again,",
                 "  or have the superuser run, once per database (idempotent; keeps data, roles and passwords):"]
        lines += [_manual_provision(cfg, cfg.services[n]) for n in blocked]
        lines.append("  (system cluster with peer authentication: sudo -u postgres env PE_DB_ADMIN_URL="
                     "'postgresql:///<database>?host=/var/run/postgresql&port=<port>' PYTHONPATH=… python -m PE.ops.db "
                     "provision …)")
        raise C.Refused("\n".join(lines))

    try:
        # ---- 2. the superuser step: databases, roles, ownership, extensions, verifier ------------------------------
        for n in names:
            svc = cfg.services[n]
            if plan[n]["missing_db"] and args.provision != "never":
                run.say(f"\n── {n}: create database {svc.database}   (superuser)")
                if run.dry_run:
                    run.say("   (dry run: not executed)")
                    run.record(f"{n}: create database", "WOULD RUN")
                else:
                    create_database(cfg, svc.database)
                    run.say("   → ok")
                    run.record(f"{n}: create database", "ok")
            if plan[n]["provision"]:
                argv = ["-m", "PE.ops.db", "provision", "--service", n, "--database", svc.database]
                if any(cfg.get(f"PE_DB_PASSWORD_{r.upper()}") for r in probes[n].get("cluster_roles", []) + [
                        C.RUNTIME_ROLE[n], C.MIGRATOR_ROLE[n]]):
                    argv.append("--passwords-from-env")
                env = {"PE_DB_ADMIN_URL": C.with_database(cfg.admin_url, svc.database)}
                env.update({k: v for k, v in cfg.values.items() if k.startswith("PE_DB_PASSWORD_")})
                run.command(f"{n}: provision the role model   (superuser; reasons: "
                            f"{'; '.join(plan[n]['why']) or ('new database' if plan[n]['missing_db'] else '--provision always')})",
                            svc, argv, env, cfg, count_findings=False)
            else:
                run.record(f"{n}: provision the role model", "not needed")
        if not run.dry_run and any(plan[n]["provision"] or plan[n]["missing_db"] for n in names):
            probes = {n: D.run_probe(cfg, cfg.services[n], cfg.services[n].migration_url, as_migration=True)
                      for n in names}
            for n in names:
                if not probes[n].get("reachable") or "schema" not in probes[n]:
                    run.say(f"\n   {n}: cannot be read with the migration credential after provisioning: "
                            f"{probes[n].get('error', {}).get('message')}")
                    raise StepFailed(f"{n}: inspect after provisioning")
                plan[n]["state"] = probes[n]["schema"]["state"]

        # ---- 3. twin ----------------------------------------------------------------------------------------------
        # (The M10 pre-flight, twin/preflight/m10_infrastructure_preflight.sql, is NOT run here, before or after: it is
        # an operator's read-only report for versions 25–27 and answers "STOP: unexpected schema version" on a
        # version-28 database. Whoever wants it runs it BEFORE this command — the doctor says so while it applies.)
        if "twin" in names:
            svc = cfg.services["twin"]
            v = probes["twin"].get("schema", {}).get("version") or ""
            if v.isdigit() and 25 <= int(v) <= 27 and plan["twin"]["state"] == "behind":
                run.say(f"\n   note: twin is at {v}. The M10 pre-flight (twin/preflight/m10_infrastructure_preflight.sql) "
                        "only reports on versions 25–27: after this step it answers 'STOP: unexpected schema version' "
                        "(its own rule; not an upgrade failure). This tool does not run it.")
            if plan["twin"]["state"] == "foreign":
                raise C.Refused(f"database {svc.database} holds tables but no twin identity marker: it is not a twin "
                                "database, and the twin schema is only installed into an empty, dedicated one")
            run.command("twin: migrate apply", svc, ["-m", "PE.twin.migrate", "apply", "--database", svc.database],
                        {"TWIN_MIGRATION_DATABASE_URL": svc.migration_url, "TWIN_ENV": "development"}, cfg)
        # ---- 4. commerce ------------------------------------------------------------------------------------------
        if "commerce" in names:
            svc = cfg.services["commerce"]
            run.command("commerce: db_migrate apply", svc, ["-m", "PE.commerce.scripts.db_migrate", "apply"],
                        {"COMMERCE_MIGRATION_DATABASE_URL": svc.migration_url,
                         "COMMERCE_MIGRATION_SET_ROLE": OWNER["commerce"], "DATABASE_URL": svc.runtime_url,
                         "COMMERCE_ENV": "development"}, cfg, cwd=C.PE_ROOT / "commerce")
        # ---- 5. weespas -------------------------------------------------------------------------------------------
        if "weespas" in names:
            svc = cfg.services["weespas"]
            state = plan["weespas"]["state"]
            env, cwd = _weespas_env(cfg, svc), C.PE_ROOT / "weespas"
            mod = ["-m", "PE.weespas.scripts.db_migrate"]
            if state in ("empty", "unknown") and not (run.dry_run and state == "unknown"):
                run.command("weespas: db_migrate install   (empty database)", svc, [*mod, "install"], env, cfg, cwd=cwd)
            elif state == "unknown":
                run.say("\n── weespas: install | upgrade | adopt-legacy — decided after provisioning (the database "
                        "cannot be read before it)")
                run.record("weespas: schema", "WOULD RUN (state decided after provisioning)")
            elif state == "legacy":
                run.command("weespas: adopt-legacy --dry-run   (a pre-Alembic legacy database: the plan)", svc,
                            [*mod, "adopt-legacy", "--database", svc.database, "--dry-run"], env, cfg, cwd=cwd)
                if not args.adopt_legacy:
                    raise C.Refused(
                        f"database {svc.database} is a pre-Alembic legacy Weespas database. Adopting it is a one-time, "
                        "verified, single-transaction change of existing data structures: take a backup, read the "
                        "plan above, then run this command again with --adopt-legacy.\n"
                        f"  backup:  pg_dump -Fc -h <host> -p <port> -U weespas_backup -d {svc.database} -f "
                        f"~/.local/share/pe-db-backups/{svc.database}-before-adoption.dump")
                run.command("weespas: adopt-legacy", svc, [*mod, "adopt-legacy", "--database", svc.database], env, cfg,
                            cwd=cwd)
            elif state == "ahead":
                run.say("\n── weespas: the database is at a NEWER revision than this checkout — not touched "
                        "(update the checkout)")
                run.record("weespas: schema", "SKIPPED (database newer than the checkout)")
                run.findings += 1
            else:
                run.command(f"weespas: db_migrate upgrade   ({state})", svc, [*mod, "upgrade"], env, cfg, cwd=cwd)
        # ---- 6. grants + privilege audit -----------------------------------------------------------------------------
        for n in names:
            svc = cfg.services[n]
            run.command(f"{n}: grants + privilege audit", svc,
                        ["-m", "PE.ops.db", "grant", "--service", n, "--database", svc.database],
                        {"PE_DB_MIGRATION_URL": svc.migration_url}, cfg)
        # ---- 7. assertion keys (when configured) + the development marker (when asked) ----------------------------
        if not run.dry_run:
            probes = {n: D.run_probe(cfg, cfg.services[n], cfg.services[n].migration_url, as_migration=True)
                      for n in names}
        register_keys(run, cfg, names, probes)
        if args.mark_development:
            for n in names:
                mark_development(run, cfg, cfg.services[n])
    except StepFailed as exc:
        _summary(run)
        run.say(f"\nRESULT: FAILED at step “{exc}”. The step's own transaction was rolled back; earlier steps stay "
                "applied (each is idempotent). Fix what the step's output says, then run this command again.")
        return EXIT_FAILED
    except C.Refused:
        _summary(run)
        raise

    # ---- 8. doctor ---------------------------------------------------------------------------------------------------
    _summary(run)
    if run.dry_run:
        run.say("\nRESULT: DRY RUN — nothing was changed. Run without --dry-run to apply the steps above.")
        return EXIT_OK
    run.say("\n── doctor (runtime credentials, read-only)\n")
    doc_probes = {n: D.run_probe(cfg, cfg.services[n], cfg.services[n].runtime_url) for n in names}
    lines, rc = D.render(cfg, doc_probes, D.checkout_head(), names=names)
    run.say("\n".join("   " + ln for ln in lines))
    if run.findings and rc == EXIT_OK:
        run.say(f"\nRESULT: the databases are ready, but {run.findings} step finding(s) above need attention.")
        return EXIT_FINDINGS
    return rc


def _summary(run: Run) -> None:
    run.say("\n── steps")
    for title, status, dt in run.steps:
        run.say(f"   {status:<28} {dt:6.1f} s   {title}")
