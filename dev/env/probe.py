"""python -m PE.dev.env.probe SERVICE — one database, inspected READ-ONLY, as JSON on stdout.

Runs in the SERVICE's own Python environment (its models are imported to compare the schema), started by doctor.py /
upgrade.py. The connection URL comes from PE_ENV_PROBE_URL (never the command line) and is never printed. Every
statement runs with `default_transaction_read_only=on` and a statement timeout: this module cannot change a database.

It reuses the checks the services run themselves — nothing is re-implemented here:
  weespas   core/schema_check.schema_findings, ops/db runtime_self_check + row_security_findings
  commerce  core/schema_check.schema_findings, core/rls.findings, ops/db runtime_self_check
  twin      twin/schema_check.ready (schema at this release + runtime privileges), twin/migrate.applied / drift
plus the facts the upgrade needs: the role model on the server, who owns what, the assertion verifier's version and
registered keys (names only), and the data-mode facts (what kind of data the database holds).

PE_ENV_PROBE_AS = runtime (default) | migration: with the MIGRATION credential the runtime-privilege checks are
skipped (they would only say that the migrator is not a runtime role) and the verifier is read as the owner role.
"""
from __future__ import annotations

import json
import os
import sys
import traceback

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

READ_ONLY = "-c default_transaction_read_only=on -c statement_timeout=60000 -c lock_timeout=5000"


def classify(exc: BaseException) -> dict:
    """A connection / query failure in words — kind, the server's first line (never a credential)."""
    detail = getattr(exc, "orig", None) or exc
    msg = str(detail).strip()
    low = msg.lower()
    code = getattr(detail, "pgcode", None)
    if "password authentication failed" in low or "no password supplied" in low:
        kind = "credential"
    elif "connection refused" in low or "timed out" in low or "could not connect" in low \
            or "could not translate host name" in low:
        kind = "unreachable"
    elif "does not exist" in low and "database" in low:
        kind = "no-database"
    elif "does not exist" in low and "role" in low:
        kind = "no-role"
    elif "permission denied for database" in low:
        kind = "no-connect-privilege"
    else:
        kind = "error"
    return {"kind": kind, "sqlstate": code, "type": type(detail).__name__, "message": msg.splitlines()[0] if msg else ""}


def _scalar(conn, sql: str, **kw):
    return conn.execute(text(sql), kw).scalar()


def _exists(conn, table: str) -> bool:
    # the catalog, not to_regclass(): a name lookup needs USAGE on the schema, which not every credential has
    return bool(_scalar(conn, "SELECT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                              "WHERE n.nspname = 'public' AND c.relname = :t)", t=table))


def _count(conn, table: str, where: str = "") -> object:
    """Rows this credential can see (row security applies) — None when the table does not exist, an error string
    when the credential may not read it."""
    if not _exists(conn, table):
        return None
    try:
        with conn.begin_nested():
            return int(_scalar(conn, f"SELECT count(*) FROM public.{table} {where}"))  # nosec B608 — fixed names
    except SQLAlchemyError as exc:
        return f"unreadable ({classify(exc)['message']})"


def _groups(conn, table: str, column: str) -> object:
    if not _exists(conn, table):
        return None
    try:
        with conn.begin_nested():
            return {str(k): int(v) for k, v in conn.execute(text(
                f"SELECT {column}, count(*) FROM public.{table} GROUP BY 1 ORDER BY 1"))}  # nosec B608 — fixed names
    except SQLAlchemyError as exc:
        return f"unreadable ({classify(exc)['message']})"


def own_tables(conn, schema: str = "public") -> list[str]:
    return [r[0] for r in conn.execute(text("""
        SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = :s AND c.relkind IN ('r','p')
           AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e'
                           AND d.classid = 'pg_class'::regclass)
         ORDER BY 1"""), {"s": schema})]


def common(conn, model, as_migration: bool) -> dict:
    """What every service shares: who we are, the cluster's databases and roles, ownership, extensions, verifier."""
    from PE.ops.db import assertions as A
    out: dict = {}
    row = conn.execute(text("""
        SELECT current_database(), session_user::text, current_setting('server_version'),
               COALESCE(host(inet_server_addr()), 'unix-socket'), inet_server_port(),
               (SELECT rolsuper FROM pg_roles WHERE rolname = session_user),
               current_setting('transaction_read_only')""")).one()
    out["identity"] = {"database": row[0], "user": row[1], "server_version": row[2], "server_addr": row[3],
                       "server_port": row[4], "superuser": bool(row[5]), "read_only_transaction": row[6]}
    out["identity"]["can_act_as_owner"] = bool(_scalar(
        conn, "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :o) AND pg_has_role(session_user, "
              "(SELECT oid FROM pg_roles WHERE rolname = :o), 'MEMBER')", o=model.owner))
    out["identity"]["kind"] = ("runtime" if row[1] in model.runtime else "backup" if row[1] == model.backup else
                               "migrator" if row[1] == model.migrator else "superuser" if row[5] else "other")
    out["databases"] = [
        {"name": r[0], "owner": r[1], "connect": bool(r[2]), "marker": r[3]} for r in conn.execute(text("""
            SELECT d.datname, pg_get_userbyid(d.datdba), has_database_privilege(session_user, d.datname, 'CONNECT'),
                   shobj_description(d.oid, 'pg_database')
              FROM pg_database d WHERE NOT d.datistemplate ORDER BY 1"""))]
    existing = {r[0]: {"login": bool(r[1]), "inherit": bool(r[2]), "super": bool(r[3])} for r in conn.execute(text(
        "SELECT rolname, rolcanlogin, rolinherit, rolsuper FROM pg_roles WHERE rolname !~ '^pg_'"))}
    out["cluster_roles"] = sorted(existing)
    out["roles"] = {"present": [r for r in model.all_roles if r in existing],
                    "missing": [r for r in model.all_roles if r not in existing],
                    "migrator_member_of_owner": bool(_scalar(
                        conn, "SELECT pg_has_role(:m, :o, 'MEMBER')", m=model.migrator, o=model.owner))
                    if model.migrator in existing and model.owner in existing else None}
    # Other login roles that may still connect to this database: a legacy application role kept during a cut-over.
    out["other_logins_with_connect"] = sorted(
        r for r, a in existing.items()
        if a["login"] and not a["super"] and r not in model.all_roles
        and _scalar(conn, "SELECT has_database_privilege(:r, current_database(), 'CONNECT')", r=r))
    schema_owner = _scalar(conn, "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = :s",
                           s=model.schema)
    db_owner = _scalar(conn, "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()")
    foreign = [(r[0], r[1]) for r in conn.execute(text("""
        SELECT c.relname, pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = :s AND c.relkind IN ('r','p','v','m','S') AND pg_get_userbyid(c.relowner) <> :o
           AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e'
                           AND d.classid = 'pg_class'::regclass)
         ORDER BY 1"""), {"s": model.schema, "o": model.owner})]
    have_ext = {r[0]: r[1] for r in conn.execute(text("SELECT extname, extversion FROM pg_extension"))}
    verifier: dict = {"expected_version": A.VERSION, "installed": False, "version": None, "owner": None}
    owner_of_pe_auth = _scalar(conn, "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = :s",
                               s=A.SCHEMA)
    if owner_of_pe_auth is not None:
        verifier.update(installed=True, owner=owner_of_pe_auth)
        try:
            with conn.begin_nested():
                v = A.installed_version(conn)
                verifier["version"] = "no USAGE for this credential" if v == A.NO_USAGE else v
        except SQLAlchemyError as exc:
            verifier["version"] = f"unreadable ({classify(exc)['message']})"
    out["provisioning"] = {
        "schema_owner": schema_owner, "database_owner": db_owner, "expected_owner": model.owner,
        "provisioned": schema_owner == model.owner and db_owner == model.owner and not out["roles"]["missing"],
        "objects_not_owned_by_owner": len(foreign), "examples": [f"{n} ({o})" for n, o in foreign[:5]],
        "extensions": {e: have_ext.get(e) for e in model.extensions},
        "extensions_missing": [e for e in model.extensions if e not in have_ext],
        "verifier": verifier}
    reasons = []
    if out["roles"]["missing"]:
        reasons.append("role(s) of this release's model are missing: " + ", ".join(out["roles"]["missing"]))
    if schema_owner != model.owner:
        reasons.append(f"schema {model.schema} is owned by {schema_owner}, not {model.owner}")
    if db_owner != model.owner:
        reasons.append(f"the database is owned by {db_owner}, not {model.owner}")
    if out["roles"]["migrator_member_of_owner"] is False:
        reasons.append(f"{model.migrator} is not a member of {model.owner} (it could not SET ROLE)")
    if foreign:
        reasons.append(f"{len(foreign)} object(s) of schema {model.schema} are not owned by {model.owner} "
                       f"(e.g. {', '.join(f'{n} ({o})' for n, o in foreign[:3])})")
    if out["provisioning"]["extensions_missing"]:
        reasons.append("extension(s) missing: " + ", ".join(out["provisioning"]["extensions_missing"]))
    if model.verifier:
        if not verifier["installed"]:
            reasons.append(f"the database assertion verifier (schema {A.SCHEMA}) is not installed")
        elif isinstance(verifier["version"], int) and verifier["version"] != A.VERSION:
            reasons.append(f"the assertion verifier is version {verifier['version']}; this release needs {A.VERSION}")
        elif verifier["version"] is None:
            reasons.append("the assertion verifier is incomplete (pe_auth.version() is missing)")
        elif verifier["owner"] != model.verifier:
            reasons.append(f"schema {A.SCHEMA} is owned by {verifier['owner']}, not {model.verifier}")
    out["needs_provision"] = reasons
    return out


def keys(conn, audience: str, required: list, assume: str = "") -> dict:
    """The registered issuer keys of `audience` — key id, issuer, purposes, presenters, whether in force. Names only:
    no modulus, no fingerprint. `pe_auth.key_status` is the verifier's own read function (runtime roles may call it)."""
    from PE.ops.db import assertions as A
    out: dict = {"audience": audience, "inspectable": False, "keys": [], "missing": []}
    if not _scalar(conn, "SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                         "WHERE n.nspname = :s AND p.proname = 'key_status'", s=A.SCHEMA):
        out["reason"] = "the assertion verifier is not installed"
        return out
    try:
        with conn.begin_nested():
            rows = [dict(r._mapping) for r in conn.execute(text("SELECT * FROM pe_auth.key_status(:a)"),
                                                           {"a": audience})]
    except SQLAlchemyError as exc:
        out["reason"] = classify(exc)["message"]
        return out
    out["inspectable"] = True
    for r in rows:
        out["keys"].append({k: (list(v) if isinstance(v, (list, tuple)) else (v if isinstance(v, (bool, int)) else str(v)))
                            for k, v in r.items() if k in ("kid", "issuer", "purposes", "presenters", "in_force")})
    for purpose, presenter, profile in required:
        if not any(r.get("in_force") and purpose in (r.get("purposes") or ()) and presenter in (r.get("presenters") or ())
                   for r in rows):
            out["missing"].append({"purpose": purpose, "presenter": presenter, "profile": profile})
    return out


def _assume(out: dict, model, as_migration: bool) -> str:
    return model.owner if (as_migration and out["roles"]["migrator_member_of_owner"]
                           and not out["identity"]["superuser"]) else ""


def probe_weespas(conn, as_migration: bool) -> dict:
    from PE.ops.db import assertions as A
    from PE.ops.db import privileges as P
    from PE.weespas.core import schema_check as SC
    model = P.WEESPAS
    out = common(conn, model, as_migration)
    tables = own_tables(conn)
    head = SC.expected_head()
    rev = None
    if _exists(conn, "alembic_version"):
        revs = [r[0] for r in conn.execute(text("SELECT version_num FROM alembic_version"))]
        rev = revs[0] if len(revs) == 1 else (",".join(revs) or None)
    if not tables:
        state = "empty"
    elif rev is None:
        state = "legacy"                               # tables, but not under Alembic
    elif rev == head:
        state = "current"
    else:
        try:
            known = SC._script().get_revision(rev) is not None
        except Exception:                                            # noqa: BLE001 — alembic's own error family
            known = False
        state = "behind" if known else "ahead"
    out["schema"] = {"state": state, "version": rev, "expected": head, "tables": len(tables),
                     "kind": "alembic revision"}
    stats: dict = {}
    found = {"schema": SC.schema_findings(conn, stats=stats) if state != "empty" else
             ["the schema is not installed (the database holds no table)"],
             "row_security": P.row_security_findings(conn, schema=model.schema) if state != "empty" else []}
    if not as_migration and state != "empty":
        found["privileges"] = P.runtime_self_check(conn, append_only=model.append_only, guards=model.guards)
    out["compared"] = stats
    out["findings"] = found
    # The workers' own key (profile weespas-worker) is optional in development: without it the retention sweep
    # fails closed and nothing else is affected (dev/weespas-celery.sh) — not a readiness requirement.
    out["keys"] = keys(conn, A.AUD_WEESPAS, [("user", "weespas_app", "weespas-api")],
                       assume=_assume(out, model, as_migration))
    out["data"] = {"users": _count(conn, "users"), "properties": _count(conn, "properties"),
                   "building_links": _count(conn, "listing_building_identity")}
    return out


def probe_commerce(conn, as_migration: bool) -> dict:
    from PE.commerce.core import rls
    from PE.commerce.core import schema_check as SC
    from PE.ops.db import assertions as A
    from PE.ops.db import privileges as P
    model = P.COMMERCE
    out = common(conn, model, as_migration)
    tables = own_tables(conn)
    stats: dict = {}
    schema_f = SC.schema_findings(conn, stats=stats) if tables else \
        ["the schema is not installed (the database holds no table)"]
    out["schema"] = {"state": "empty" if not tables else ("current" if not schema_f else "behind"),
                     "version": f"{len(tables)} tables", "expected": f"{stats.get('tables_checked', '?')} model tables",
                     "tables": len(tables), "kind": "model comparison (Commerce has no version table)"}
    found = {"schema": schema_f, "row_security": rls.findings(conn) if tables else []}
    if not as_migration and tables:
        found["privileges"] = P.runtime_self_check(conn, append_only=model.append_only, guards=model.guards,
                                                   schema=model.schema, migration_only=model.migration_only)
    out["compared"] = stats
    out["findings"] = found
    out["keys"] = keys(conn, A.AUD_COMMERCE, [("tenant", "commerce_app", "commerce-tenant"),
                                                ("building_review", "commerce_references", "commerce-review")],
                       assume=_assume(out, model, as_migration))
    out["data"] = {
        "shops_visible": _count(conn, "shops"), "sellers_visible": _count(conn, "sellers"),
        "listings_visible": _count(conn, "listings"),
        "synthetic_provenance_rows": _count(conn, "synthetic_provenance"),
        "development_shop_placements": _count(conn, "dev_shop_placements"),
        "development_simulated_sales": _count(conn, "dev_simulated_sales"),
        "note": "counts are the rows THIS credential can see (row security applies); null = the table does not exist"}
    return out


def probe_twin(conn, as_migration: bool) -> dict:
    from PE.ops.db import assertions as A
    from PE.ops.db import privileges as P
    from PE.twin import migrate as M
    from PE.twin import schema_check as SC
    model = P.TWIN
    out = common(conn, model, as_migration)
    tables = own_tables(conn)
    known = M.migrations()
    latest = known[-1].version
    have = M.applied(conn)
    current = max(have) if have else None
    if not tables:
        state = "empty"
    elif current is None:
        state = "foreign"                              # tables, but no twin marker: not a twin database
    elif current == latest:
        state = "current"
    else:
        state = "behind" if current < latest else "ahead"
    out["schema"] = {"state": state, "version": None if current is None else f"{current:04d}",
                     "expected": f"{latest:04d}", "tables": len(tables), "kind": "twin_schema_migrations",
                     "pending": [f"{m.version:04d}_{m.name}" for m in known if m.version not in have]}
    found: dict = {}
    if state == "empty":
        found["schema"] = ["the schema is not installed (the database holds no table)"]
    elif state == "foreign":
        found["schema"] = [f"the database holds {len(tables)} table(s) but no twin identity marker: it is not a twin "
                           "database"]
    else:
        found["schema"] = M.drift(conn, known) + (SC.findings(conn, model) if as_migration else [])
        if not as_migration:
            found["readiness"] = SC.ready(conn, model)
    out["findings"] = found
    out["keys"] = keys(conn, A.AUD_TWIN, [("session", "twin_reviewer", "twin-session")],
                       assume=_assume(out, model, as_migration))
    out["data"] = {
        "admin_units": _count(conn, "admin_unit"),
        "m4_runs_by_evidence_class": _groups(conn, "m4_run", "evidence_class"),
        "building_identities_by_origin_class": _groups_where(conn) if _exists(conn, "asset") else None,
        "identity_admissions": _count(conn, "identity_admission"),
        "note": "development identities = buildings of origin_class 'simulated' admitted from an "
                "'artificial_test_fixture' run; counts are the rows THIS credential can see"}
    return out


def _groups_where(conn) -> object:
    try:
        with conn.begin_nested():
            return {str(k): int(v) for k, v in conn.execute(text(
                "SELECT origin_class, count(*) FROM public.asset WHERE kind = 'building' GROUP BY 1 ORDER BY 1"))}
    except SQLAlchemyError as exc:
        return f"unreadable ({classify(exc)['message']})"


PROBES = {"weespas": probe_weespas, "commerce": probe_commerce, "twin": probe_twin}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in PROBES:
        print("usage: python -m PE.dev.env.probe {weespas|commerce|twin}   (URL: PE_ENV_PROBE_URL)", file=sys.stderr)
        return 2
    service = argv[0]
    url = os.environ.get("PE_ENV_PROBE_URL", "")
    as_migration = os.environ.get("PE_ENV_PROBE_AS", "runtime") == "migration"
    out: dict = {"service": service, "as": "migration" if as_migration else "runtime", "reachable": False}
    if not url.startswith("postgresql"):
        out["error"] = {"kind": "not-configured", "message": "no PostgreSQL URL"}
        print(json.dumps(out))
        return 0
    engine = create_engine(url, poolclass=NullPool,
                           connect_args={"options": READ_ONLY, "connect_timeout": 8,
                                         "application_name": "pe-dev-env-doctor"})
    try:
        with engine.connect() as conn:
            out["reachable"] = True
            if as_migration:
                # The migrator holds nothing but the right to act as the owner role: read as the owner (the session
                # stays read-only). A credential that may not act as it is reported by the caller (can_act_as_owner).
                from PE.ops.db import privileges as P
                owner = P.MODELS[service].owner
                if conn.execute(text(
                        "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :o) AND NOT (SELECT rolsuper FROM "
                        "pg_roles WHERE rolname = session_user) AND pg_has_role(session_user, (SELECT oid FROM "
                        "pg_roles WHERE rolname = :o), 'MEMBER')"), {"o": owner}).scalar():
                    conn.execute(text(f"SET ROLE {conn.dialect.identifier_preparer.quote(owner)}"))
                conn.commit()                       # a rolled-back SET ROLE is undone; the session stays read-only
            out.update(PROBES[service](conn, as_migration))
            conn.rollback()
    except SQLAlchemyError as exc:
        # also a failure AFTER connecting (a statement timeout, a refused read): the inspection is incomplete, and an
        # incomplete inspection is reported as "not inspected" — never as a partial "ready"
        out["connected"], out["reachable"] = out["reachable"], False
        out["error"] = classify(exc)
    except Exception as exc:                                         # noqa: BLE001 — reported, never a traceback dump
        out["connected"], out["reachable"] = out["reachable"], False
        out["error"] = {"kind": "probe-failed", "type": type(exc).__name__, "message": str(exc).splitlines()[0][:300],
                        "where": traceback.format_exc().strip().splitlines()[-3:]}
    finally:
        engine.dispose()
    print(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
