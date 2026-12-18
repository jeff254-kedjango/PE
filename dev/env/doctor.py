"""`doctor` — a READ-ONLY diagnosis of the local development environment's three databases.

For each service (twin, commerce, weespas): is the database reachable with the configured RUNTIME credential; is the
role model there; who owns the schema; the assertion verifier's version and the registered keys (names only); the
schema version against this release's head; every finding of the service's own readiness check; what kind of data the
database holds — and, for every finding, the exact command that fixes it.

It never writes: each service is inspected by `PE.dev.env.probe` in that service's Python environment, on a
connection forced to read-only transactions with a statement timeout. A database it cannot reach with the credentials
it was given is reported as NOT INSPECTED, with the reason — never guessed, never counted as ready.

Exit status: 0 every database inspected and ready · 1 findings, or a database could not be inspected · 2 usage /
configuration error.
"""
from __future__ import annotations

import json
import subprocess  # nosec B404 — runs only this package's probe under the configured service interpreters (list argv)
import time
from pathlib import Path
from typing import Optional

from sqlalchemy.engine import make_url

from PE.dev.env import EXIT_FINDINGS, EXIT_OK
from PE.dev.env import config as C

UPGRADE = str(C.PE_ROOT / "dev" / "env" / "upgrade.sh")
PROFILES_NOTE = ("commerce-tenant + commerce-review (the session authority's key), twin-session (the same key), "
                 "weespas-api, weespas-worker")


def run_probe(cfg: C.Config, svc: C.Service, url: Optional[str], *, as_migration: bool = False,
              timeout: int = 180) -> dict:
    """One service's probe, in its own interpreter. Always returns a dict (reachable False + error on any failure)."""
    base = {"service": svc.name, "as": "migration" if as_migration else "runtime", "reachable": False}
    if not url:
        return {**base, "error": {"kind": "not-configured", "message": "no URL configured"}}
    if svc.python is None:
        return {**base, "error": {"kind": "no-python", "message": f"no Python environment for {svc.name}"}}
    extra = {"PE_ENV_PROBE_URL": url, "PE_ENV_PROBE_AS": "migration" if as_migration else "runtime"}
    cwd = C.PE_ROOT / "weespas" if svc.name == "weespas" else (C.PE_ROOT / "commerce" if svc.name == "commerce"
                                                               else C.import_root())
    if svc.name == "weespas":
        # The models are imported to compare the schema: the settings must load. Nothing here reaches the database
        # but the probe's own read-only connection.
        extra.update(DATABASE_URL=url, APP_ENV=cfg.taps.get("weespas") or "development",
                     SECRET_KEY=cfg.get("PE_WEESPAS_SECRET_KEY") or "doctor-" + "0" * 48)
    elif svc.name == "commerce":
        extra.update(DATABASE_URL=url, COMMERCE_ENV=cfg.taps.get("commerce") or "development")
    else:
        extra.update(TWIN_ENV=cfg.taps.get("twin") or "development")
    try:
        r = subprocess.run([str(svc.python), "-m", "PE.dev.env.probe", svc.name], cwd=str(cwd),  # nosec B603
                           env=C.child_env(cfg, extra), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {**base, "error": {"kind": "timeout", "message": f"the probe did not finish in {timeout} s"}}
    line = next((ln for ln in reversed(r.stdout.splitlines()) if ln.startswith("{")), None)
    if line is None:
        tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["no output"]
        return {**base, "error": {"kind": "probe-failed", "message": tail[0][:300]}}
    return json.loads(line)


def _hostport_db(url: Optional[str]) -> tuple[str, str]:
    try:
        u = make_url(url or "")
        return f"{u.host or '127.0.0.1'}:{u.port or 5432}", u.database or "DATABASE"
    except Exception:                                                # noqa: BLE001
        return "HOST:PORT", "DATABASE"


def provision_cmd(service: str, url: Optional[str]) -> str:
    hostport, db = _hostport_db(url)
    return (f"cd {C.import_root()} && PE_DB_ADMIN_URL=postgresql://<superuser>@{hostport}/{db} "
            f"python -m PE.ops.db provision --service {service} --database {db}")


def fixes_for(cfg: C.Config, svc: C.Service, p: dict, cluster: Optional[dict]) -> list[tuple[str, list[str], str]]:
    """[(category, findings, fix command)] — every finding with the command that fixes it."""
    out: list[tuple[str, list[str], str]] = []
    hostport, db = _hostport_db(svc.runtime_url)
    if not p.get("reachable"):
        err = p.get("error", {})
        kind = err.get("kind")
        why = f"{err.get('message', '')}".strip()
        if cluster and kind in ("credential", "error", "no-connect-privilege", "no-role") and svc.runtime_url \
                and db not in [d["name"] for d in cluster.get("databases", [])]:
            # The server asks for the password before it says that the database does not exist; the shared catalog,
            # read from another database of the same cluster, already knows.
            kind, why = "no-database", f"database {db!r} does not exist on this cluster (first error: {why})"
        if kind == "not-configured":
            fix = (f"add to {cfg.env_file}:  {C.RUNTIME_ENV[svc.name]}=postgresql+psycopg2://"
                   f"{C.RUNTIME_ROLE[svc.name]}@127.0.0.1:5433/{svc.name}   (password: ~/.pgpass)")
        elif kind == "credential":
            fix = (f"add the password to ~/.pgpass (chmod 600):  {hostport}:{db}:{C.RUNTIME_ROLE[svc.name]}:<password>  "
                   f"— or have a superuser set one: PE_DB_PASSWORD_{C.RUNTIME_ROLE[svc.name].upper()}=… "
                   f"python -m PE.ops.db provision --service {svc.name} --database {db} --passwords-from-env")
        elif kind == "unreachable":
            fix = (f"start PostgreSQL at {hostport} (Ubuntu system cluster: pg_lsclusters; sudo pg_ctlcluster 14 main "
                   "start — a private cluster: pg_ctl -D <dir> start, PE/dev/README.md §3)")
        elif kind == "no-database":
            owned = [d["name"] for d in (cluster or {}).get("databases", [])
                     if d["owner"] == f"{svc.name}_owner"]
            fix = (f"database {db!r} does not exist on {hostport}. " + (
                f"This cluster has database(s) owned by {svc.name}_owner: {', '.join(owned)} — if that is the "
                f"{svc.name} database, set {C.RUNTIME_ENV[svc.name]} (and {C.MIGRATION_ENV[svc.name]}) to it. Otherwise: "
                if owned else "") + f"create and install it:  {UPGRADE}   (needs {C.ADMIN_ENV}, a superuser)")
        elif kind == "no-role":
            fix = f"the role does not exist — provision the role model:  {UPGRADE}   or  {provision_cmd(svc.name, svc.runtime_url)}"
        elif kind == "no-connect-privilege":
            fix = f"the role may not connect — provision grants CONNECT:  {UPGRADE}   or  {provision_cmd(svc.name, svc.runtime_url)}"
        elif kind == "no-python":
            fix = f"build the environment: {C.PE_ROOT}/ci/test-backend.sh {svc.name}   (or set {C.VENV_ENV[svc.name]} in dev/dev.env)"
        else:
            fix = "read the message above; if it persists, run the probe by hand: python -m PE.dev.env.probe " + svc.name
        out.append(("NOT INSPECTED", [f"{kind}: {why}"], fix))
        return out
    if p.get("needs_provision"):
        out.append(("role model / provisioning", list(p["needs_provision"]),
                    f"{UPGRADE}   (with {C.ADMIN_ENV} set — a superuser), or by hand:  "
                    f"{provision_cmd(svc.name, svc.runtime_url)}"))
    found = p.get("findings", {})
    state = p.get("schema", {}).get("state")
    per_service = {
        "twin": f"TWIN_MIGRATION_DATABASE_URL=postgresql+psycopg2://twin_migrator@{hostport}/{db} "
                f"python -m PE.twin.migrate apply --database {db}",
        "commerce": f"COMMERCE_MIGRATION_DATABASE_URL=postgresql+psycopg2://commerce_migrator@{hostport}/{db} "
                    f"COMMERCE_MIGRATION_SET_ROLE=commerce_owner DATABASE_URL=<runtime url> "
                    f"python -m PE.commerce.scripts.db_migrate apply",
        "weespas": f"ALEMBIC_DATABASE_URL=postgresql+psycopg2://weespas_migrator@{hostport}/{db} "
                   f"ALEMBIC_SET_ROLE=weespas_owner python -m PE.weespas.scripts.db_migrate "
                   + {"empty": "install", "legacy": f"adopt-legacy --database {db} --dry-run   (then without --dry-run)"
                      }.get(state, "upgrade")}[svc.name]
    schema_like = [*found.get("schema", []), *found.get("row_security", []), *found.get("readiness", [])]
    if schema_like or state in ("empty", "behind", "legacy", "foreign"):
        if state == "foreign":
            fix = ("this is not a twin database: point PE_TWIN_API_DATABASE_URL / PE_TWIN_MIGRATION_DATABASE_URL at "
                   "the dedicated twin database (an EMPTY one is installed by the upgrade)")
        elif state == "ahead":
            fix = "the database is NEWER than this checkout: update the checkout (git pull); do not downgrade by hand"
        else:
            fix = f"{UPGRADE}   — or this service alone (from {C.import_root()}):  {per_service}"
        out.append((f"schema ({state})", schema_like or [f"the schema is {state}"], fix))
    if found.get("privileges"):
        out.append(("runtime privileges", found["privileges"],
                    f"{UPGRADE}   (re-applies the grants; a credential that is not the runtime role → correct "
                    f"{C.RUNTIME_ENV[svc.name]})"))
    k = p.get("keys", {})
    if k.get("inspectable") and k.get("missing"):
        lines = [f"no issuer key in force for purpose {m['purpose']} presented by {m['presenter']} "
                 f"(profile {m['profile']})" for m in k["missing"]]
        fix = "; ".join(
            f"PE_DB_ADMIN_URL=postgresql://<superuser>@{hostport}/{db} python -m PE.ops.db assertion-key-register "
            f"--service {svc.name} --database {db} --profile {m['profile']} --kid <KID> --public-key <public.pem>"
            for m in k["missing"])
        out.append(("assertion keys (signed-in writes fail closed without them)", lines,
                    fix + f"   — or set the PE_DEV_*_DB_ASSERTION_* variables (dev/env/env.example) and run {UPGRADE}"))
    return out


def render(cfg: C.Config, probes: dict[str, dict], head: str, names=None) -> tuple[list[str], int]:
    names = [n for n in C.SERVICES if names is None or n in names]
    L: list[str] = []
    L.append("PE development environment — doctor (READ-ONLY: forced read-only transactions; nothing was changed)")
    L.append(f"  when       {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}")
    L.append(f"  checkout   {C.PE_ROOT}   {head}")
    L.append(f"  config     {cfg.env_file} " + ("(present)" if cfg.env_file_present else "(ABSENT — using the process "
             "environment and conventional defaults; cp dev/dev.env.example dev/dev.env, then dev/env/env.example)"))
    taps = ", ".join(f"{s}={cfg.taps.get(s) or 'unset (the launcher default applies)'}" for s in C.SERVICES)
    L.append(f"  taps       {taps}")
    L.append(f"  twin BIM   {bim_root_state(cfg)}")
    L.append(f"  scanner    {scanner_state(cfg)}")
    cluster = next((p for p in probes.values() if p.get("reachable")), None)
    if cluster:
        dbs = ", ".join(f"{d['name']} (owner {d['owner']}" + (f"; marker {d['marker']}" if d.get("marker") else "")
                        + ")" for d in cluster["databases"]
                        if d["owner"].split("_")[0] in C.SERVICES or d["name"] in C.SERVICES)
        L.append(f"  cluster    PostgreSQL {cluster['identity']['server_version']} at "
                 f"{cluster['identity']['server_addr']}:{cluster['identity']['server_port']}; "
                 f"PE databases seen: {dbs or 'none'}")
    total = 0
    not_inspected: list[str] = []
    commands: list[str] = []
    for name in names:
        svc, p = cfg.services[name], probes[name]
        L.append("")
        L.append(f"== {name:<9} {C.describe(svc.runtime_url)}   [{svc.runtime_from or 'not configured'}]")
        fixes = fixes_for(cfg, svc, p, cluster)
        if not p.get("reachable"):
            not_inspected.append(name)
            L.append("  reachable   NO — this database could NOT be inspected")
            if cluster:
                roles = set(cluster.get("cluster_roles", []))
                model_roles = sorted(r for r in roles if r.startswith(f"{name}_"))
                owned = [d["name"] for d in cluster["databases"] if d["owner"] == f"{name}_owner"]
                L.append(f"  seen from another database of the same cluster (shared catalogs only): roles "
                         f"{', '.join(model_roles) or 'none'}; database(s) owned by {name}_owner: "
                         f"{', '.join(owned) or 'none'}; a database named {make_url(svc.runtime_url).database if svc.runtime_url else name!r}: "
                         + ("exists" if any(d['name'] == (make_url(svc.runtime_url).database if svc.runtime_url else name)
                                            for d in cluster['databases']) else "DOES NOT EXIST"))
            L.append("  NOT KNOWN   schema version, tables, guards, row security, verifier, keys, data — nothing "
                     "inside this database was read")
        else:
            i, r, pv, sc = p["identity"], p["roles"], p["provisioning"], p["schema"]
            L.append(f"  reachable   yes — database {i['database']} as {i['user']}"
                     + (" (SUPERUSER)" if i["superuser"] else "") + f"; read-only transaction: {i['read_only_transaction']}")
            L.append(f"  role model  {len(r['present'])}/{len(r['present']) + len(r['missing'])} roles present"
                     + (f"; MISSING: {', '.join(r['missing'])}" if r["missing"] else "")
                     + f"; migrator may act as owner: {'yes' if r['migrator_member_of_owner'] else 'NO' if r['migrator_member_of_owner'] is False else 'unknown'}"
                     + (f"; other login roles with CONNECT: {', '.join(p['other_logins_with_connect'])}"
                        if p.get("other_logins_with_connect") else ""))
            L.append(f"  ownership   schema: {pv['schema_owner']}; database: {pv['database_owner']} (expected "
                     f"{pv['expected_owner']}); objects owned by someone else: {pv['objects_not_owned_by_owner']}"
                     + (f" — {', '.join(pv['examples'])}" if pv["examples"] else ""))
            ext = ", ".join(f"{e} {v or 'MISSING'}" for e, v in pv["extensions"].items()) or "none required"
            v = pv["verifier"]
            L.append(f"  extensions  {ext}")
            L.append("  verifier    " + (f"pe_auth version {v['version']} (this release: {v['expected_version']}), owner "
                                         f"{v['owner']}" if v["installed"] else "pe_auth NOT INSTALLED"))
            L.append(f"  schema      {sc['version']} — this release: {sc['expected']} — {sc['state'].upper()}"
                     + (f"; pending: {', '.join(sc['pending'])}" if sc.get("pending") else "")
                     + f"   [{sc['kind']}; {sc['tables']} tables"
                     + (f"; compared {p['compared'].get('tables_checked')} model tables / "
                        f"{p['compared'].get('columns_checked')} columns" if p.get("compared") else "") + "]")
            k = p.get("keys", {})
            if k.get("inspectable"):
                shown = "; ".join(f"{x.get('kid')} [{x.get('issuer')}: {','.join(x.get('purposes') or [])} → "
                                  f"{','.join(x.get('presenters') or [])}; {'in force' if x.get('in_force') else 'NOT in force'}]"
                                  for x in k["keys"]) or "none registered"
                L.append(f"  keys        {k['audience']}: {shown}")
            else:
                L.append(f"  keys        not inspectable with this credential ({k.get('reason', 'no reason given')})")
            L.append("  data        " + "; ".join(f"{a}={b}" for a, b in p.get("data", {}).items() if a != "note"))
            marker = next((d.get("marker") for d in p["databases"] if d["name"] == i["database"]), None)
            L.append(f"  data mode   database marker: {marker or 'none'}"
                     + ("" if marker else "  (development data may only be written to a database marked "
                        "'pe-demo-seed:development' — dev/env/README.md §4)"))
        n = sum(len(f) for _c, f, _x in fixes)
        total += n
        for category, findings, fix in fixes:
            L.append(f"  FINDINGS — {category}: {len(findings)}")
            for f in findings[:40]:
                L.append(f"    - {f}")
            if len(findings) > 40:
                L.append(f"    … and {len(findings) - 40} more")
            L.append(f"    fix: {fix}")
            commands.append(fix)
        L.append(f"  VERDICT     " + ("NOT INSPECTED" if not p.get("reachable") else
                                      ("READY" if not n else f"NOT READY — {n} finding(s)")))
    adv = advisories(cfg, {n: probes[n] for n in names})
    if adv:
        L.append("")
        L.append("ADVISORIES (not counted as findings — what the development tap still needs):")
        for a in adv:
            L.append(f"  - {a}")
    L.append("")
    if total == 0 and not not_inspected:
        L.append(f"RESULT: READY — {', '.join(names)}: at this release, and the runtime credentials are fit to serve.")
        return L, EXIT_OK
    L.append(f"RESULT: NOT READY — {total} finding(s)"
             + (f"; NOT INSPECTED: {', '.join(not_inspected)}" if not_inspected else ""))
    L.append("WHAT TO RUN (in this order; each is safe to re-run):")
    seen = []
    if any(c.startswith(UPGRADE) for c in commands):
        seen.append(UPGRADE)
        L.append(f"  1. {UPGRADE}        (add --dry-run first to see the plan; needs the migration credentials in "
                 "dev/dev.env — dev/env/env.example)")
    for c in commands:
        if c.startswith(UPGRADE) or c in seen:
            continue
        seen.append(c)
        L.append(f"  {len(seen)}. {c}")
    L.append(f"  then: {C.PE_ROOT}/dev/env/doctor.sh   → RESULT: READY")
    return L, EXIT_FINDINGS


def bim_root_state(cfg: C.Config) -> str:
    """PE_TWIN_BIM_ROOT (→ TWIN_BIM_ROOT of the twin API, M12): a file-system fact, not a database one."""
    root = cfg.get("PE_TWIN_BIM_ROOT") or cfg.get("TWIN_BIM_ROOT")
    if not root:
        return "PE_TWIN_BIM_ROOT not set — the twin API's BIM routes answer 503 (dev/env/env.example)"
    path = Path(root).expanduser()
    inside = C.PE_ROOT == path or C.PE_ROOT in path.parents
    if not path.is_dir():
        return f"PE_TWIN_BIM_ROOT={path} DOES NOT EXIST — create it (mkdir -p) or the BIM routes fail"
    return (f"PE_TWIN_BIM_ROOT={path} (exists, {sum(1 for x in path.iterdir() if x.is_dir())} product directories)"
            + ("  WARNING: inside the repository — use a directory outside it" if inside else ""))


def scanner_state(cfg: C.Config) -> str:
    """Which upload scanner the Weespas launcher would hand over (weespas/shopfloor/scanner.py) — configuration only."""
    name = (cfg.get("SHOPFLOOR_SCANNER") or cfg.get("PE_WEESPAS_SHOPFLOOR_SCANNER")).strip().lower()
    tap = cfg.taps.get("weespas") or "unset"
    if not name:
        return ("none configured — uploads (shop-floor attachments, M12 condition evidence, IFC) FAIL CLOSED; "
                "development: PE_WEESPAS_SHOPFLOOR_SCANNER=local-test (dev/env/env.example)")
    if name == "local-test":
        if tap in ("development", "dev", "test", "local"):
            return "local-test (DEVELOPMENT / TEST engine: EICAR only, no statement about safety) — tap " + tap
        return (f"local-test with the Weespas tap {tap!r}: REFUSED there — Weespas does not select it outside "
                "development / test (no scanner → nothing is released; the engine answers "
                "test-engine-refused-in-production). Production needs clamd.")
    return f"{name} — tap {tap}"


def advisories(cfg: C.Config, probes: dict[str, dict]) -> list[str]:
    """Data-mode facts worth acting on. Never a readiness finding: an empty development database is a ready one."""
    out: list[str] = []
    seed_doc = C.PE_ROOT / "docs" / "commerce" / "development-seed.md"
    for name in [n for n in C.SERVICES if n in probes]:
        p = probes[name]
        if not p.get("reachable"):
            continue
        db = p["identity"]["database"]
        marker = next((d.get("marker") for d in p["databases"] if d["name"] == db), None)
        if not marker:
            out.append(f"{name}: database {db} is not marked as a development database — the development seed and "
                       f"development identities refuse it. To mark it:  {UPGRADE} --mark-development")
        for legacy in p.get("other_logins_with_connect", []):
            hostport, _ = _hostport_db(cfg.services[name].runtime_url)
            out.append(f"{name}: login role {legacy!r} (not part of the role model) may still connect to {db} — a "
                       f"previous application role. When nothing uses it:  PE_DB_ADMIN_URL=postgresql://<superuser>@"
                       f"{hostport}/{db} python -m PE.ops.db retire-legacy --service {name} --database {db} "
                       f"--legacy-role {legacy}")
        data = p.get("data", {})
        if name == "twin":
            if data.get("admin_units") == 0:
                out.append("twin: no administrative units (counties) are loaded — building-linked features have no "
                           "county to resolve. Genuine geoBoundaries ADM1:  TWIN_DATABASE_URL=<twin_worker url> "
                           "python -m PE.twin.ingest_m3 <accepted M3 ingest-bundle.json>")
            ids = data.get("building_identities_by_origin_class")
            if isinstance(ids, dict) and not ids:
                out.append("twin: no building identity is visible — on the development tap, development identities "
                           f"are issued by the seeder for genuine M4 candidate footprints: {seed_doc}")
        if name == "twin":
            ver = p.get("schema", {}).get("version") or ""
            if ver.isdigit() and 25 <= int(ver) <= 27 and p["schema"].get("state") == "behind":
                hostport, _ = _hostport_db(cfg.services[name].runtime_url)
                out.append(f"twin: at {ver} with {', '.join(p['schema'].get('pending', []))} pending. ORDER: the M10 "
                           "pre-flight (twin/preflight/m10_infrastructure_preflight.sql, read-only) is written for "
                           f"versions 25–27 — if you want its report, run it NOW, BEFORE {UPGRADE}:  psql "
                           f"\"postgresql://twin_migrator@{hostport}/{db}\" -v ON_ERROR_STOP=1 -f {C.PE_ROOT}/twin/"
                           "preflight/m10_infrastructure_preflight.sql  — never after: on a version-28 database it "
                           "answers 'STOP: unexpected schema version', which is the script's own rule, not a defect "
                           "of the upgrade. dev/env never runs it.")
            elif ver.isdigit() and int(ver) >= 28:
                out.append("twin: at version " + ver + " — do NOT run twin/preflight/m10_infrastructure_preflight.sql "
                           "any more (it knows versions 25–27 and answers 'STOP: unexpected schema version' here); "
                           "the readiness of this database is what this doctor reports")
        if name == "twin" and not (cfg.get("PE_TWIN_BIM_ROOT") or cfg.get("TWIN_BIM_ROOT")):
            out.append("twin: PE_TWIN_BIM_ROOT is not set — M12 BIM submission / products answer 503 until a "
                       "development-only directory outside the repository is configured (dev/env/env.example)")
        if name == "weespas" and not (cfg.get("SHOPFLOOR_SCANNER") or cfg.get("PE_WEESPAS_SHOPFLOOR_SCANNER")):
            out.append("weespas: no upload scanner configured — every upload fails closed. Development tap: "
                       "PE_WEESPAS_SHOPFLOOR_SCANNER=local-test in dev/dev.env (never on the production tap)")
        if name == "commerce" and data.get("synthetic_provenance_rows") in (None, 0):
            out.append(f"commerce: no development (synthetic) population — to seed shops linked to development "
                       f"identities: {seed_doc}")
    return out


def checkout_head() -> str:
    try:
        r = subprocess.run(["git", "-C", str(C.PE_ROOT), "rev-parse", "--short", "HEAD"],  # nosec B603 B607
                           capture_output=True, text=True, timeout=10)
        d = subprocess.run(["git", "-C", str(C.PE_ROOT), "status", "--porcelain"],  # nosec B603 B607
                           capture_output=True, text=True, timeout=30)
        n = len([ln for ln in d.stdout.splitlines() if ln.strip()])
        return f"(tree = {r.stdout.strip()} + {n} changed path(s))"
    except Exception:                                                # noqa: BLE001
        return ""


def diagnose(cfg: C.Config) -> dict[str, dict]:
    return {name: run_probe(cfg, cfg.services[name], cfg.services[name].runtime_url) for name in C.SERVICES}


def main(args) -> int:
    cfg = C.load(default_server=args.server)
    probes = diagnose(cfg)
    lines, rc = render(cfg, probes, checkout_head())
    print("\n".join(lines))
    if args.json:
        Path(args.json).write_text(json.dumps({"exit": rc, "probes": probes}, indent=2, default=str), encoding="utf-8")
    return rc
