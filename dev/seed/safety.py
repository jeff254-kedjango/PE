"""Refusals, target identification, tripwires and read-only probes — everything that runs BEFORE a write.

Order of the gates (each refuses with exit status 3 and writes nothing):
  1. environment: COMMERCE_ENV / TWIN_ENV / APP_ENV (and PE_WEESPAS_APP_ENV) = production → refused; live provider
     credentials (M-Pesa, Africa's Talking, a non-stub payment rail, eTIMS enabled) → refused;
  2. URLs, parsed WITHOUT connecting: PostgreSQL only, an explicit loopback host (127.0.0.1 / ::1 / localhost), an
     explicit port, no libpq overrides in the query string (host=, hostaddr=, service=, passfile= …) → else refused.
     The three targets must be three different databases;
  3. probes, each in a READ-ONLY transaction (``default_transaction_read_only=on`` at connect AND
     ``SET TRANSACTION READ ONLY``, then ``transaction_read_only`` checked): the server really is loopback on that
     port; the login is not a superuser / BYPASSRLS / CREATEROLE role; the database IS what it claims (Weespas:
     ``users`` + ``auth_sessions``; Commerce: ``businesses`` + ``shops`` + ``memberships`` + the ``pe_auth`` verifier;
     Twin: ``twin_database_identity`` purpose ``weespas-twin-spatial-core``) and is not one of the others;
  4. for --apply only: PE_DEMO_SEED_ALLOW=1, and every database is POSITIVELY marked for development data by
     whoever owns it (``COMMENT ON DATABASE <db> IS …``) — a target that cannot be proven so is refused (fail closed):
       * a DISPOSABLE database: marker ``pe-demo-seed:disposable`` (or ``…:test-fixture``), on any port that is not a
         standing cluster's (5432 / 5433);
       * the STANDING DEVELOPMENT environment (the cluster on 127.0.0.1:5433 — the Owner seeds his own development
         databases): marker ``pe-demo-seed:development`` on every target database AND the operator's explicit
         ``PE_DEMO_SEED_STANDING_DEVELOPMENT=1``. Neither alone is enough; a disposable marker is not accepted on a
         standing port, and the development marker is not accepted without the flag. Port 5432 (the system cluster)
         is never a target. Production stays refused by gate 1 whatever the markers say.

Tripwires (both phases): a ``sys.addaudithook`` hook refuses every Python socket connection / name lookup that is not
loopback and counts attempts; the Weespas phase replaces every SMS / e-mail / WhatsApp / M-Pesa send function with
one that raises and counts. The report carries both counters — they must be 0.
"""
from __future__ import annotations

import ipaddress
import os
import socket
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field

from PE.dev.seed.config import STANDING_DEVELOPMENT_PORTS, STANDING_PORTS

DISPOSABLE_MARKER = "pe-demo-seed:disposable"
TEST_FIXTURE_MARKER = "pe-demo-seed:disposable:test-fixture"
# The STANDING development environment: set by the operator on each of HIS development databases, never by the seeder.
DEVELOPMENT_MARKER = "pe-demo-seed:development"
STANDING_FLAG = "PE_DEMO_SEED_STANDING_DEVELOPMENT"
LOOPBACK_NAMES = frozenset({"127.0.0.1", "::1", "localhost"})
_ALLOWED_QUERY = frozenset({"sslmode", "connect_timeout", "application_name"})
READ_ONLY_OPTIONS = "-c default_transaction_read_only=on -c statement_timeout=60000"
EXIT_REFUSED = 3


class Refused(RuntimeError):
    """A safety gate refused the run. Nothing was written."""


# ----------------------------- 1. environment -----------------------------

PRODUCTION_VARS = ("COMMERCE_ENV", "TWIN_ENV", "APP_ENV", "PE_WEESPAS_APP_ENV")
LIVE_PROVIDER_VARS = ("MPESA_CONSUMER_KEY", "MPESA_CONSUMER_SECRET", "MPESA_PASSKEY", "MPESA_SHORTCODE", "AT_API_KEY")


def refuse_production(env: Mapping[str, str] = os.environ) -> None:
    for var in PRODUCTION_VARS:
        if (env.get(var) or "").strip().lower().startswith("prod"):
            raise Refused(f"{var}={env.get(var)}: the development seeder never runs in production")


def refuse_live_providers(env: Mapping[str, str] = os.environ) -> None:
    bad = [v for v in LIVE_PROVIDER_VARS if (env.get(v) or "").strip()]
    if (env.get("PAYMENT_RAIL") or "stub").strip().lower() != "stub":
        bad.append("PAYMENT_RAIL")
    if (env.get("MPESA_ENV") or "sandbox").strip().lower() != "sandbox":
        bad.append("MPESA_ENV")
    if (env.get("ETIMS_ENABLED") or "").strip().lower() in ("1", "true", "yes", "on"):
        bad.append("ETIMS_ENABLED")
    if bad:
        raise Refused("refusing to run with live provider settings in the environment: " + ", ".join(sorted(bad)))


# ----------------------------- 2. URLs -----------------------------

@dataclass(frozen=True)
class TargetSpec:
    kind: str                      # weespas | commerce | twin
    host: str
    port: int
    database: str
    username: str
    url: str = field(repr=False)

    @property
    def label(self) -> str:        # never carries a password
        return f"{self.kind}:{self.username}@{self.host}:{self.port}/{self.database}"


def parse_target(kind: str, url: str) -> TargetSpec:
    if not url:
        raise Refused(f"PE_DEMO_SEED_{kind.upper()}_DATABASE_URL is not set")
    from sqlalchemy.engine import make_url
    try:
        u = make_url(url)
    except Exception:
        raise Refused(f"{kind}: not a database URL") from None
    if not u.drivername.startswith("postgresql"):
        raise Refused(f"{kind}: only PostgreSQL targets are supported")
    host = (u.host or "").strip().lower()
    if host not in LOOPBACK_NAMES:
        raise Refused(f"{kind}: host {host or '(unix socket / default)'} is not loopback — remote or implicit "
                      "database hosts are refused")
    if u.port is None:
        raise Refused(f"{kind}: the port must be explicit")
    extra = set(u.query) - _ALLOWED_QUERY
    if extra:
        raise Refused(f"{kind}: connection overrides are refused: {', '.join(sorted(extra))}")
    if not u.database:
        raise Refused(f"{kind}: no database name")
    return TargetSpec(kind=kind, host=host, port=int(u.port), database=u.database, username=u.username or "",
                      url=url)


def parse_targets(env, kinds=("weespas", "commerce", "twin")) -> dict[str, TargetSpec]:
    urls = {"weespas": env.weespas_url, "commerce": env.commerce_url, "twin": env.twin_url}
    specs = {k: parse_target(k, urls[k]) for k in kinds}
    seen = {}
    for spec in specs.values():
        key = (spec.port, spec.database)
        if key in seen:
            raise Refused(f"{spec.kind} and {seen[key]} name the same database ({spec.database}) — three distinct "
                          "databases are required")
        seen[key] = spec.kind
    return specs


def standing_opt_in(env=None) -> bool:
    """The operator's explicit opt-in for the standing development environment (an Environment, or os.environ)."""
    if env is None:
        return (os.environ.get(STANDING_FLAG) or "").strip() == "1"
    return bool(getattr(env, "standing_development", False))


def refuse_for_apply(spec: TargetSpec, env=None) -> None:
    """Before ANY connection: a standing cluster's port is a target only for the standing DEVELOPMENT cluster and
    only with the operator's explicit opt-in (the marker is checked after the read-only probe: apply_refusals)."""
    if spec.port not in STANDING_PORTS:
        return
    if spec.port in STANDING_DEVELOPMENT_PORTS and standing_opt_in(env):
        return
    if spec.port in STANDING_DEVELOPMENT_PORTS:
        raise Refused(f"{spec.label}: port {spec.port} is a standing cluster — --apply targets it only as the standing "
                      f"DEVELOPMENT environment, with the operator's explicit opt-in ({STANDING_FLAG}=1) and the "
                      f"marker '{DEVELOPMENT_MARKER}' on every target database")
    raise Refused(f"{spec.label}: port {spec.port} is a standing cluster — --apply never targets it")


def marker_refusal(spec: TargetSpec, marker, env=None) -> str | None:
    """Why the database's marker does not permit development data here (None = it does)."""
    standing = spec.port in STANDING_PORTS
    if marker == DEVELOPMENT_MARKER:
        if not standing_opt_in(env):
            return (f"database {spec.database} is marked '{DEVELOPMENT_MARKER}' (a standing development database) but "
                    f"{STANDING_FLAG}=1 is not set — the operator opts in explicitly")
        return None
    if standing:
        return (f"database {spec.database} on standing port {spec.port} is not marked '{DEVELOPMENT_MARKER}' "
                f"(COMMENT ON DATABASE {spec.database} IS '{DEVELOPMENT_MARKER}') — a standing database is seeded "
                "only when its owner marked it for development data")
    if marker in (DISPOSABLE_MARKER, TEST_FIXTURE_MARKER):
        return None
    return (f"database {spec.database} carries no disposable marker (COMMENT ON DATABASE … IS "
            f"'{DISPOSABLE_MARKER}') — cannot be proven disposable")


# ----------------------------- tripwires -----------------------------

class _Tripwire:
    def __init__(self):
        self.network_refused = 0
        self.provider_calls = 0
        self.installed = False
        self.lock = threading.Lock()
        self.events: list[str] = []

    def note(self, what: str) -> None:
        with self.lock:
            if len(self.events) < 20:
                self.events.append(what)

    def report(self) -> dict:
        return {"network_guard": self.installed, "non_loopback_connections_refused": self.network_refused,
                "provider_calls_refused": self.provider_calls, "events": list(self.events)}


TRIPWIRE = _Tripwire()


def _is_loopback(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode(errors="replace")
    host = str(host).strip("[]").lower()
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


def _audit(event: str, args) -> None:
    if event == "socket.connect":
        sock, address = args[0], args[1]
        if getattr(sock, "family", None) in (socket.AF_INET, socket.AF_INET6):
            host = address[0] if isinstance(address, tuple) and address else address
            if not _is_loopback(host):
                TRIPWIRE.network_refused += 1
                TRIPWIRE.note(f"connect {host}")
                raise ConnectionRefusedError(f"pe-dev-seed network guard: non-loopback connection to {host} refused")
    elif event == "socket.getaddrinfo":
        host = args[0]
        if not _is_loopback(host):
            TRIPWIRE.network_refused += 1
            TRIPWIRE.note(f"resolve {host}")
            raise OSError(f"pe-dev-seed network guard: name lookup of {host!r} refused")


def install_network_guard() -> None:
    """Refuse (and count) every non-loopback Python socket connection and name lookup in this process. libpq
    connections are made by C code the hook does not see; they go only to URLs parse_target accepted."""
    if not TRIPWIRE.installed:
        sys.addaudithook(_audit)
        TRIPWIRE.installed = True


def _refusing(name: str):
    def refused(*_a, **_k):
        TRIPWIRE.provider_calls += 1
        TRIPWIRE.note(f"provider {name}")
        raise RuntimeError(f"pe-dev-seed provider tripwire: {name} is never called by the seeder")
    return refused


def disarm_providers(modules) -> list[str]:
    """Replace every send / deliver / notify / STK function of ``modules`` with one that refuses and counts."""
    replaced = []
    for mod in modules:
        for name in dir(mod):
            if name.startswith(("send", "deliver", "_send", "notify", "stk", "initiate")):
                obj = getattr(mod, name)
                if callable(obj) and not isinstance(obj, type):
                    setattr(mod, name, _refusing(f"{mod.__name__}.{name}"))
                    replaced.append(f"{mod.__name__}.{name}")
    return replaced


# ----------------------------- 3. read-only probes -----------------------------

def read_only_engine(spec: TargetSpec, application_name: str = "pe-dev-seed:probe"):
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool
    return create_engine(spec.url, poolclass=NullPool,
                         connect_args={"options": READ_ONLY_OPTIONS, "connect_timeout": 5,
                                       "application_name": application_name})


class ReadOnly:
    """A connection whose every transaction is READ ONLY (checked) — the only way the probes read."""

    def __init__(self, spec: TargetSpec):
        self.spec = spec
        self.engine = read_only_engine(spec)

    def __enter__(self):
        from sqlalchemy import text
        self.conn = self.engine.connect()
        self.tx = self.conn.begin()
        self.conn.execute(text("SET TRANSACTION READ ONLY"))
        if self.conn.execute(text("SHOW transaction_read_only")).scalar() != "on":
            raise Refused(f"{self.spec.label}: could not open a read-only transaction")
        return self

    def scalar(self, sql: str, params=None):
        from sqlalchemy import text
        return self.conn.execute(text(sql), params or {}).scalar()

    def first(self, sql: str, params=None):
        from sqlalchemy import text
        return self.conn.execute(text(sql), params or {}).first()

    def try_scalar(self, sql: str, params=None):
        """A read that may be refused (privilege / missing relation): None, and the transaction goes on."""
        from sqlalchemy import text
        sp = self.conn.begin_nested()
        try:
            v = self.conn.execute(text(sql), params or {}).scalar()
            sp.commit()
            return v
        except Exception as exc:                       # noqa: BLE001 — reported, not raised
            sp.rollback()
            return ("error", type(exc).__name__)

    def __exit__(self, *exc):
        try:
            self.tx.rollback()                         # a read-only transaction: nothing to keep
        finally:
            self.conn.close()
            self.engine.dispose()


_IDENTITY = {
    "weespas": ("users", "auth_sessions"),
    "commerce": ("businesses", "shops", "memberships", "membership_invitations", "listings", "shop_orders"),
    "twin": ("twin_database_identity", "twin_schema_migrations"),
}
_FOREIGN = {
    "weespas": ("businesses", "twin_database_identity"),
    "commerce": ("users", "twin_database_identity"),
    "twin": ("users", "businesses"),
}

ADMITTED_IDENTITIES_SQL = """
SELECT count(*) FROM identity_admission ia
  JOIN asset a ON a.asset_uid = ia.asset_uid
  JOIN wsp_identity_ledger l ON l.wsp_id = a.wsp_id AND l.asset_uid = a.asset_uid
 WHERE a.kind = 'building' AND a.status = 'active' AND a.origin_class <> 'simulated'
"""


# Development identities (twin/identity/development.py): simulated, admitted from an artificial run, carrying the
# development attribute. Never counted as genuine admitted identities (the query above excludes simulated origins).
DEVELOPMENT_IDENTITIES_SQL = """
SELECT count(DISTINCT a.asset_uid) FROM asset a
  JOIN attribute_assertion x ON x.asset_uid = a.asset_uid AND x.attribute = 'development_m4_candidate'
 WHERE a.kind = 'building' AND a.origin_class = 'simulated'
"""


def probe(spec: TargetSpec, *, authority_kid: str = "", schema_check: bool = False) -> dict:
    """Everything the plan needs to know about one target — read-only. Raises Refused only for facts that make
    even a dry run meaningless (not reachable as described, not the database it claims to be)."""
    out: dict = {"target": spec.label}
    with ReadOnly(spec) as r:
        out["server_version"] = r.scalar("SHOW server_version")
        out["database"] = r.scalar("SELECT current_database()")
        addr = r.first("SELECT host(inet_server_addr()), inet_server_port()")
        out["server_addr"], out["server_port"] = (addr[0], addr[1]) if addr else (None, None)
        if out["database"] != spec.database:
            raise Refused(f"{spec.label}: connected to {out['database']}, not {spec.database}")
        if out["server_addr"] is not None and not _is_loopback(out["server_addr"]):
            raise Refused(f"{spec.label}: the server answered from {out['server_addr']} (not loopback)")
        if out["server_port"] is not None and int(out["server_port"]) != spec.port:
            raise Refused(f"{spec.label}: the server listens on {out['server_port']}, not {spec.port} "
                          "(a proxy in between is refused)")
        role = r.first("SELECT session_user, current_user, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                       "FROM pg_roles WHERE rolname = session_user")
        out["login"] = {"session_user": role[0], "current_user": role[1], "superuser": bool(role[2]),
                        "bypassrls": bool(role[3]), "createrole": bool(role[4]), "createdb": bool(role[5])}
        out["marker"] = r.scalar("SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                                 "WHERE datname = current_database()")
        present = {t: bool(r.scalar("SELECT to_regclass(:t) IS NOT NULL", {"t": "public." + t}))
                   for t in _IDENTITY[spec.kind] + _FOREIGN[spec.kind]}
        missing = [t for t in _IDENTITY[spec.kind] if not present[t]]
        foreign = [t for t in _FOREIGN[spec.kind] if present[t]]
        if missing:
            raise Refused(f"{spec.label}: not a {spec.kind} database (missing {', '.join(missing)})")
        if foreign:
            raise Refused(f"{spec.label}: holds another service's tables ({', '.join(foreign)}) — refused")
        out["identity"] = "verified"
        if spec.kind == "weespas":
            out["users_total"] = r.try_scalar("SELECT count(*) FROM users")
            out["users_demo"] = r.try_scalar("SELECT count(*) FROM users WHERE email LIKE 'pe-demo.%@example.invalid'")
        elif spec.kind == "commerce":
            out["pe_auth"] = bool(r.scalar("SELECT to_regnamespace('pe_auth') IS NOT NULL"))
            if not out["pe_auth"]:
                raise Refused(f"{spec.label}: no pe_auth verifier — not a provisioned Commerce database")
            if authority_kid:
                out["authority_key_registered"] = r.try_scalar(
                    "SELECT count(*) > 0 FROM pe_auth.key_status('pe-db:commerce') WHERE kid = :k AND in_force "
                    "AND 'tenant' = ANY(purposes)", {"k": authority_kid})
            out["financial_authority_rows"] = r.try_scalar("SELECT count(*) FROM commerce_financial_authority_in_force")
            # only a dry run imports Commerce code here: a phase must configure Commerce's settings BEFORE the first
            # import (commerce.configure_commerce_env), so it never lets a probe load them first
            out["schema"] = _commerce_schema(r) if schema_check else "checked by the phase (not in this probe)"
        else:
            ident = r.first("SELECT instance_uid::text, purpose FROM twin_database_identity")
            if ident is None or ident[1] != "weespas-twin-spatial-core":
                raise Refused(f"{spec.label}: twin_database_identity is missing or not the twin's")
            out["twin_instance_uid"] = ident[0]
            out["schema_version"] = r.try_scalar("SELECT max(version) FROM twin_schema_migrations")
            out["admitted_building_identities"] = r.try_scalar(ADMITTED_IDENTITIES_SQL)
            out["development_building_identities"] = r.try_scalar(DEVELOPMENT_IDENTITIES_SQL)
            out["admin_units"] = r.try_scalar("SELECT count(*) FROM admin_unit")
            out["admin_boundary_versions"] = r.try_scalar("SELECT count(*) FROM admin_boundary_version")
            out["counties_admitted"] = _admitted_counties(r)
    return out


def _admitted_counties(r: ReadOnly) -> list:
    """Which of the three counties have a genuine (non-test-fixture) boundary version in this twin."""
    from sqlalchemy import text
    sp = r.conn.begin_nested()
    try:
        rows = r.conn.execute(text(
            "SELECT DISTINCT lower(u.name) FROM admin_unit u JOIN admin_boundary_version v USING (admin_unit_uid) "
            "WHERE u.level = 'county' AND v.legal_status <> 'test_fixture'")).scalars().all()
        sp.commit()
    except Exception:                                               # noqa: BLE001 — unreadable = not established
        sp.rollback()
        return []
    out = []
    for c in ("nairobi", "mombasa", "nakuru"):
        if any(name == c or name.startswith(c + " ") for name in rows):
            out.append(c)
    return out


def _commerce_schema(r: ReadOnly) -> str:
    try:
        os.environ.setdefault("DATABASE_URL", r.spec.url)          # Commerce settings need one; nothing connects
        from PE.commerce.core.schema_check import schema_findings  # Commerce venv only
    except Exception:                                               # noqa: BLE001
        return "not checked (Commerce code not importable here)"
    sp = r.conn.begin_nested()
    try:
        findings = schema_findings(r.conn)
        sp.commit()
    except Exception as exc:                                        # noqa: BLE001
        sp.rollback()
        return f"not checked ({type(exc).__name__})"
    return "complete" if not findings else "findings: " + "; ".join(findings[:5])


def apply_refusals(spec: TargetSpec, facts: dict, env) -> list[str]:
    """Why --apply must not write to this target (empty = it may)."""
    out = []
    if not env.allow:
        out.append("PE_DEMO_SEED_ALLOW=1 is not set (explicit opt-in)")
    try:
        refuse_for_apply(spec, env)
    except Refused as exc:
        out.append(str(exc))
    login = facts.get("login", {})
    for flag in ("superuser", "bypassrls", "createrole"):
        if login.get(flag):
            out.append(f"the login {login.get('session_user')} is {flag.upper()} — the seeder never bypasses the "
                       "application's controls; use the service's runtime role")
    why = marker_refusal(spec, facts.get("marker"), env)
    if why:
        out.append(why)
    return out


def assess(env, kinds=("weespas", "commerce", "twin"), *, for_apply: bool, schema_check: bool = False,
           tolerate_unreachable: bool = False) -> dict:
    """Gates 1–4. Returns the facts; raises Refused when --apply must not proceed (or nothing can be probed).
    ``tolerate_unreachable`` (dry run only): a target that cannot be connected to is reported, not fatal."""
    refuse_production()
    refuse_live_providers()
    specs = parse_targets(env, kinds)
    facts = {}
    for k, s in specs.items():
        try:
            facts[k] = probe(s, authority_kid=env.authority_kid, schema_check=schema_check)
        except Refused:
            raise
        except Exception as exc:                                    # noqa: BLE001 — connection failure
            if not tolerate_unreachable or "OperationalError" not in type(exc).__name__:
                raise
            facts[k] = {"target": s.label, "unreachable": type(exc).__name__}
    refusals = {k: (["unreachable"] if "unreachable" in facts[k] else apply_refusals(specs[k], facts[k], env))
                for k in specs}
    result = {"targets": facts, "apply_refusals": refusals,
              "apply_permitted": not any(refusals.values())}
    if for_apply and not result["apply_permitted"]:
        lines = [f"{k}: {why}" for k, whys in refusals.items() for why in whys]
        raise Refused("--apply refused (nothing was written):\n  " + "\n  ".join(lines))
    return result


def is_test_fixture_target(facts: dict) -> bool:
    return facts.get("marker") == TEST_FIXTURE_MARKER


def redis_url_checked(url: str) -> str | None:
    if not url:
        return None
    from urllib.parse import urlsplit
    u = urlsplit(url)
    if u.scheme not in ("redis",) or not _is_loopback(u.hostname) or not u.port:
        raise Refused("PE_DEMO_SEED_REDIS_URL must be redis://<loopback>:<explicit port>/<db>")
    if u.port == 6379:
        raise Refused("PE_DEMO_SEED_REDIS_URL: 6379 is the standing development Redis — use a disposable one")
    return url
