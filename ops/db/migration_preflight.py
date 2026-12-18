"""What a migration command checks BEFORE it changes anything, and how its failures are explained.

The migration tools (`PE.commerce.scripts.db_migrate`, `PE.weespas.scripts.db_migrate`, `PE.twin.migrate`,
`PE.ops.db`) used to report the driver's own words when they were run the way a developer naturally runs them:

    permission denied for schema public            (the runtime credential, or the migrator without SET ROLE)
    must be owner of table listings                (the same, on an existing schema)
    no schema has been selected to create in       (the migrator without SET ROLE on a provisioned database)
    permission denied to set role "twin_owner"     (a runtime credential given as the migration credential)
    role "commerce_weesstock" does not exist       (a role this release added; `provision` not re-run)

None of those says what to do. This module turns each into a refusal that names the credential in use, the one that
is needed, the variable that carries it and the exact command — and it does so before the first statement that
changes anything (`precheck`), so a refused run leaves the database exactly as it was.

It never widens a privilege: it only READS the catalog (roles, memberships, schema ownership, extensions, the
assertion verifier's version). The one behaviour it adds is the role switch a correct run always performs: in a local
(development / test) stack, when the database IS provisioned with the role model and the connecting credential is
allowed to act as the owner role (the migrator, or the provisioning superuser), the tools now `SET ROLE <owner>` even
when the *_SET_ROLE variable was left out — so the objects are owned by the owner role, as in production — instead of
failing on, or escaping, the model. A credential that may not act as the owner is refused, as before; now with a
reason.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

from sqlalchemy import text
from sqlalchemy.engine import make_url

from PE.ops.db.privileges import RoleModel


class PreflightRefused(RuntimeError):
    """The run cannot succeed as configured. Nothing was changed. `str()` is the full, actionable explanation."""


@dataclass
class Plan:
    """The result of `precheck`: the role to assume ('' = none: a single-role development stack) and what was seen."""
    set_role: str = ""
    session_user: str = ""
    superuser: bool = False
    provisioned: bool = False
    notes: list[str] = field(default_factory=list)


def _where(url: Optional[str]) -> tuple[str, str]:
    """('HOST:PORT', 'DATABASE') of a connection URL — never the user's password. Placeholders when unparsable."""
    try:
        u = make_url(url or "")
        return f"{u.host or 'HOST'}:{u.port or 5432}", (u.database or "DATABASE")
    except Exception:                                                # noqa: BLE001 — only used to word a hint
        return "HOST:PORT", "DATABASE"


def provision_command(model: RoleModel, url: Optional[str] = None, database: Optional[str] = None) -> str:
    hostport, db = _where(url)
    db = database or db
    return (f"PE_DB_ADMIN_URL=postgresql://<superuser>@{hostport}/{db} "
            f"python -m PE.ops.db provision --service {model.service} --database {db}")


def migration_url_hint(model: RoleModel, url_env: str, url: Optional[str] = None) -> str:
    hostport, db = _where(url)
    return (f"{url_env}=postgresql+psycopg2://{model.migrator}@{hostport}/{db}   "
            f"(its password: ~/.pgpass line {hostport}:{db}:{model.migrator}:<password>, never the URL in a shell "
            "history)")


def _kind(model: RoleModel, role: str) -> str:
    if role in model.runtime:
        return "a RUNTIME credential"
    if role == model.backup:
        return "the BACKUP credential"
    if role == model.migrator:
        return "the migration credential"
    return "not a role of the model"


def precheck(conn, model: RoleModel, *, url_env: str, set_role_env: Optional[str], set_role: str,
             local: bool, url: Optional[str] = None, needs_schema_change: bool = True) -> Plan:
    """Decide which role this run acts as and refuse — before any change — what cannot work.

    `conn`: a fresh connection of the configured credential, NO role assumed yet. Catalog reads only.
    `set_role`: the role the caller would assume ('' = none configured). `local`: a development / test stack (the
    single-role convenience is allowed when the database is NOT provisioned with the model).
    `needs_schema_change` False (a `status` command): nothing is refused for lacking ownership."""
    def scalar(sql: str, **kw):
        return conn.execute(text(sql), kw).scalar()

    me = scalar("SELECT session_user::text")
    plan = Plan(session_user=me, superuser=bool(scalar("SELECT rolsuper FROM pg_roles WHERE rolname = session_user")))
    existing = {r[0] for r in conn.execute(text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:n)"),
                                           {"n": list(model.all_roles)})}
    missing = [r for r in model.all_roles if r not in existing]
    schema_owner = scalar("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = :s", s=model.schema)
    plan.provisioned = model.owner in existing and schema_owner == model.owner
    hostport, db = _where(url)
    current_db = scalar("SELECT current_database()")
    prov = provision_command(model, url, current_db)

    role = set_role
    if not role and plan.provisioned and me != model.owner:
        if local and scalar("SELECT pg_has_role(session_user, :o, 'MEMBER')", o=model.owner):
            role = model.owner
            plan.notes.append(f"database {current_db} is provisioned with the {model.service} role model (schema "
                              f"{model.schema} is owned by {model.owner}): acting as {model.owner} (SET ROLE) — "
                              + (f"{set_role_env} was not set" if set_role_env else "automatic"))
        elif needs_schema_change:
            raise PreflightRefused(
                f"connected as {me} ({_kind(model, me)}), but database {current_db} is provisioned with the "
                f"{model.service} role model: schema {model.schema} is owned by {model.owner}, and only the "
                f"migration credential ({model.migrator}) may act as it. Nothing was changed.\n"
                f"  fix: run this command with the migration credential —\n"
                f"       {migration_url_hint(model, url_env, url)}\n"
                + (f"       {set_role_env}={model.owner}   (optional in development: it is now the default)\n"
                   if set_role_env else "")
                + "  or, for the whole local development environment in one command:  PE/dev/env/upgrade.sh")
    if role:
        if not scalar("SELECT 1 FROM pg_roles WHERE rolname = :r", r=role):
            raise PreflightRefused(
                f"the owner role {role} does not exist on this server: database {current_db} has not been "
                f"provisioned with the {model.service} role model. Nothing was changed.\n"
                f"  fix (a superuser, once; idempotent):\n       {prov}")
        if not scalar("SELECT pg_has_role(session_user, :o, 'MEMBER')", o=role):
            raise PreflightRefused(
                f"connected as {me} ({_kind(model, me)}); it may not act as the owner role {role} "
                f"(the server answers: permission denied to set role \"{role}\"). Schema changes use the migration "
                f"credential, never the runtime one. "
                f"Nothing was changed.\n"
                f"  fix: {migration_url_hint(model, url_env, url)}\n"
                f"  (if {model.migrator} itself is refused here, the role model is incomplete — a superuser re-runs:\n"
                f"       {prov} )")
        if needs_schema_change and missing:
            raise PreflightRefused(
                f"role(s) {', '.join(missing)} of this release's {model.service} role model do not exist: the "
                f"database was provisioned by an earlier release (or never). The schema's grants and row-security "
                f"policies name them. Nothing was changed.\n"
                f"  fix (a superuser; idempotent — existing roles, passwords and data are kept):\n       {prov}\n"
                f"  then run this command again.")
        if needs_schema_change and model.owner in existing and schema_owner not in (None, model.owner) \
                and role == model.owner:
            raise PreflightRefused(
                f"schema {model.schema} of database {current_db} is owned by {schema_owner}, not by {model.owner}: "
                f"the database has not been moved into the {model.service} role model. Nothing was changed.\n"
                f"  fix (a superuser; moves ownership to {model.owner}, keeps the data):\n       {prov}")
        plan.set_role = role
    if needs_schema_change and role:
        have = {r[0] for r in conn.execute(text("SELECT extname FROM pg_extension"))}
        lacking = [e for e in model.extensions if e not in have]
        if lacking:
            raise PreflightRefused(
                f"extension(s) {', '.join(lacking)} are not installed in database {current_db}; the owner role "
                f"cannot create them (a superuser does, when provisioning). Nothing was changed.\n"
                f"  fix:\n       {prov}\n"
                f"  (server package missing? Ubuntu: sudo apt install postgresql-<major>-postgis-3)")
        if model.verifier:
            from PE.ops.db import assertions
            present = scalar("SELECT 1 FROM pg_namespace WHERE nspname = :s", s=assertions.SCHEMA)
            # Read from the catalog, not through to_regprocedure(): the migrator has no USAGE on the verifier's
            # schema (by design), and a name lookup there would be refused.
            has_version_fn = present and scalar(
                "SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = :s AND p.proname = 'version'", s=assertions.SCHEMA)
            if not present or not has_version_fn:
                raise PreflightRefused(
                    f"the database assertion verifier (schema {assertions.SCHEMA}) is not installed in database "
                    f"{current_db}: this release's row security reads it. Nothing was changed.\n"
                    f"  fix (a superuser; idempotent):\n       {prov}")
    return plan


# ---- explaining a driver error -------------------------------------------------------------------------------------

def explain(exc: BaseException, model: RoleModel, *, url_env: str, url: Optional[str] = None,
            set_role_env: Optional[str] = None) -> list[str]:
    """Hint lines ('  fix: …') for an error the driver raised; [] when there is nothing useful to add. Read from the
    SQLSTATE and the server's message, which name a host / role / database at most — never a password."""
    detail = getattr(exc, "orig", None) or exc
    code = getattr(detail, "pgcode", None) or ""
    msg = str(detail)
    low = msg.lower()
    hostport, db = _where(url)
    prov = provision_command(model, url)
    mig = migration_url_hint(model, url_env, url)
    if "connection refused" in low or "timed out" in low or "could not connect" in low \
            or "could not translate host name" in low:
        return [f"  cause: no PostgreSQL server answered at {hostport} (the address in {url_env}).",
                "  fix: start the cluster (Ubuntu: pg_lsclusters; sudo pg_ctlcluster <major> <name> start — a private "
                "development cluster: pg_ctl -D <dir> start, PE/dev/README.md §3) or correct the host / port."]
    if "password authentication failed" in low or "no password supplied" in low or code == "28P01":
        return [f"  cause: the server refused the password of the role in {url_env}.",
                f"  fix: put it in ~/.pgpass (chmod 600) as  {hostport}:{db}:<role>:<password>  — or have a superuser "
                "set a new one:  PE_DB_PASSWORD_<ROLE>=… python -m PE.ops.db provision … --passwords-from-env"]
    if code == "3D000" or ("database" in low and "does not exist" in low):
        return [f"  cause: database {db} does not exist on {hostport}.",
                f"  fix (a superuser): createdb -h <host> -p <port> {db}; then\n       {prov}"]
    if "permission denied for database" in low or code == "28000" and "role" not in low:
        return [f"  cause: the role in {url_env} may not connect to database {db} (no CONNECT privilege).",
                f"  fix (a superuser; grants CONNECT to the model's roles only):\n       {prov}"]
    if "does not exist" in low and "role" in low:
        return [f"  cause: a role of the {model.service} role model is missing on this server (the database was "
                "provisioned by an earlier release, or never).",
                f"  fix (a superuser; idempotent):\n       {prov}"]
    if "permission denied to set role" in low:
        return [f"  cause: the credential in {url_env} may not act as the owner role {model.owner}: it is not the "
                f"migration credential ({model.migrator}).",
                f"  fix: {mig}"]
    if code == "55P03" or "lock timeout" in low or "lock_timeout" in low:
        return ["  cause: another session holds a lock this schema change needs (a running service, a worker, an "
                "open psql transaction). The change was rolled back.",
                "  fix: stop the services that use this database (or wait for the transaction to end) and run the "
                "command again;  who holds it:  SELECT pid, usename, state, query FROM pg_stat_activity "
                "WHERE datname = current_database();"]
    if code in ("42501", "3F000") or "must be owner" in low or "permission denied" in low \
            or "no schema has been selected" in low:
        lines = [f"  cause: the session is not acting as the role that owns the schema ({model.owner}).",
                 f"  fix: use the migration credential and let it act as the owner:\n       {mig}"]
        if set_role_env:
            lines.append(f"       {set_role_env}={model.owner}")
        lines.append(f"  (objects still owned by another role — a legacy application role? A superuser re-runs "
                     f"provisioning, which moves them to {model.owner}:\n       {prov} )")
        return lines
    return []


def format_refusal(command: str, exc: BaseException, hints: Sequence[str] = ()) -> str:
    detail = getattr(exc, "orig", None) or exc
    first = f"error: {command} failed: {type(detail).__name__}: {str(detail).strip()}"
    return "\n".join([first, *hints])
