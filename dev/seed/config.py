"""Profiles, targets, counting definitions and the environment of the seeder.

Counting definitions (what each target counts — reported per county × entity)
    owners      unique synthetic Weespas ACCOUNTS created to own a business (one business each)
    managers    unique synthetic Weespas accounts appointed Manager; each holds exactly ONE Manager membership, for
                one shop location (one Manager in force per scope — the OD-30 safe minimum). Accounts and Manager
                memberships are reported separately (``manager_accounts`` / ``manager_memberships``)
    staff       unique synthetic accounts holding exactly one Staff membership (one shop, one approved duty profile)
    customers   unique synthetic accounts that act only as buyers (they place the orders)
    businesses  ``businesses`` rows (registered by their Owner through the API)
    shops       ``shops`` rows = shop LOCATIONS (each a separate item of its business)
    listings    published catalogue items (``listings`` rows, created as a draft and published)
    orders      shop orders placed by checkout of a basket of 1–3 lines (``shop_orders`` rows), then moved to their
                target fulfilment state through the fulfilment API
    sales       SIMULATED paid outcomes: ``dev_simulated_sales`` rows linked to seeded orders whose fulfilment reached
                ``collected`` ("up to": at most one per order). NOT money — no financial record, receipt or settlement;
                the order is unchanged and never appears paid. (financial.py keeps the protected-workflow path for
                REAL payments; it is BLOCKED unless an Owner-approved financial authority is in force.)
A run reports, per county × entity: requested (target), planned (what the configuration and the data can support),
created, already_present (verified, unchanged), skipped (not attempted: a dependency is missing) and blocked (refused
or impossible, with the reason).

Secrets come only from the environment (or a 0600 file named by it) and are never logged or written to a manifest.
"""
from __future__ import annotations

import dataclasses
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

ENTITIES = ("owners", "managers", "staff", "customers", "businesses", "shops", "listings", "orders", "sales")
ACCOUNT_ROLES = (("owners", "owner"), ("managers", "manager"), ("staff", "staff"), ("customers", "customer"))
COUNTIES = ("nairobi", "mombasa", "nakuru")

PROFILES: dict[str, dict[str, int]] = {
    # the automated tests: a handful of everything (seconds)
    "test": dict(owners=3, managers=6, staff=8, customers=10, businesses=3, shops=6, listings=18, orders=24,
                 sales=8),
    # a developer laptop in a few minutes
    "small": dict(owners=50, managers=250, staff=500, customers=1000, businesses=50, shops=250, listings=1250,
                  orders=2000, sales=1000),
    # the assignment's population
    "default": dict(owners=1000, managers=5000, staff=10000, customers=20000, businesses=1000, shops=5000,
                    listings=25000, orders=40000, sales=20000),
}

# Nominal county weights, used ONLY while no admitted geographic coverage tells us better (the twin holds no admitted
# boundary or identity today). A county is a PLAN LABEL of the manifest: nothing geographic is written to any record.
NOMINAL_COUNTY_WEIGHTS = {"nairobi": 2, "mombasa": 1, "nakuru": 1}

DEFAULT_BATCH = 200
MAX_BATCH = 2000
DEFAULT_WORKERS = 4               # Commerce phase: worker PROCESSES, each with its own application, client and sessions
MAX_WORKERS = 8
DEFAULT_THREADS = 1               # API requests in flight per worker process (commerce.Worker._each)
MAX_THREADS = 8
STANDING_PORTS = frozenset({5432, 5433})        # the system cluster and the standing development cluster
# The standing DEVELOPMENT cluster: seedable only by an operator who opts in explicitly (safety.py: the environment
# flag PE_DEMO_SEED_STANDING_DEVELOPMENT=1 AND the marker 'pe-demo-seed:development' on every target database).
STANDING_DEVELOPMENT_PORTS = frozenset({5433})


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Targets:
    owners: int
    managers: int
    staff: int
    customers: int
    businesses: int
    shops: int
    listings: int
    orders: int
    sales: int

    @classmethod
    def from_profile(cls, profile: str, overrides: Mapping[str, int] = ()) -> Targets:
        if profile not in PROFILES:
            raise ConfigError(f"unknown profile {profile!r} (one of {', '.join(PROFILES)})")
        values = dict(PROFILES[profile])
        for k, v in dict(overrides).items():
            if k not in values:
                raise ConfigError(f"unknown target {k!r} (one of {', '.join(ENTITIES)})")
            if not isinstance(v, int) or v < 0 or v > 1_000_000:
                raise ConfigError(f"target {k} must be an integer 0..1000000")
            values[k] = v
        return cls(**values)

    def as_dict(self) -> dict:
        return dataclasses.asdict(self)

    # --- the account ordering: one telephone number per account, over every role ---
    def account_count(self, role: str) -> int:
        return {"owner": self.owners, "manager": self.managers, "staff": self.staff,
                "customer": self.customers}[role]

    def account_ordinal(self, role: str, i: int) -> int:
        base = 0
        for _entity, r in ACCOUNT_ROLES:
            if r == role:
                return base + i
            base += self.account_count(r)
        raise ConfigError(role)

    def total_accounts(self) -> int:
        return self.owners + self.managers + self.staff + self.customers


def parse_targets(items) -> dict[str, int]:
    out = {}
    for item in items or ():
        k, sep, v = item.partition("=")
        if not sep:
            raise ConfigError(f"--target expects ENTITY=N, got {item!r}")
        try:
            out[k.strip()] = int(v)
        except ValueError:
            raise ConfigError(f"--target {k}: {v!r} is not an integer") from None
    return out


def parse_weights(spec: str | None) -> dict[str, int] | None:
    if not spec:
        return None
    out = {}
    for item in spec.split(","):
        k, sep, v = item.partition("=")
        k = k.strip().lower()
        if not sep or k not in COUNTIES:
            raise ConfigError(f"--county-weights expects {','.join(c + '=N' for c in COUNTIES)}")
        out[k] = int(v)
    if any(v < 0 for v in out.values()) or sum(out.values()) <= 0:
        raise ConfigError("--county-weights: non-negative integers, at least one positive")
    return {c: out.get(c, 0) for c in COUNTIES}


@dataclass(frozen=True)
class Environment:
    """What the seeder reads from the environment. ``password`` / key paths are never printed (repr=False)."""
    weespas_url: str = ""
    commerce_url: str = ""
    twin_url: str = ""
    allow: bool = False
    password: str = field(default="", repr=False)
    authority_key_path: str = field(default="", repr=False)
    authority_kid: str = ""
    jwt_private_key_path: str = field(default="", repr=False)
    redis_url: str = ""
    state_dir: str = ""
    weespas_python: str = ""
    commerce_python: str = ""
    twin_python: str = ""
    # the MIGRATION credential of the disposable Commerce database (commerce_migrator, SET ROLE commerce_owner): the
    # only writer of the development-data tables (models/development.py) and of the simulator's retention cleanup
    commerce_migration_url: str = ""
    commerce_migration_set_role: str = ""
    # the development identity pathway and the reference workflow (identities.py, links.py)
    twin_worker_url: str = ""               # twin_worker: registers development identities, resolves references
    twin_migration_url: str = ""            # twin_migrator: writes the development policy row when it is missing
    commerce_references_url: str = ""       # commerce_references: building_references export / apply (OD-28)
    # the STANDING development environment (127.0.0.1:5433): the operator's explicit opt-in (safety.py)
    standing_development: bool = False

    @classmethod
    def read(cls, env: Mapping[str, str] = os.environ) -> Environment:
        g = lambda k: (env.get(k) or "").strip()
        return cls(
            weespas_url=g("PE_DEMO_SEED_WEESPAS_DATABASE_URL"),
            commerce_url=g("PE_DEMO_SEED_COMMERCE_DATABASE_URL"),
            twin_url=g("PE_DEMO_SEED_TWIN_DATABASE_URL"),
            allow=g("PE_DEMO_SEED_ALLOW") == "1",
            password=_password(env),
            authority_key_path=g("PE_DEMO_SEED_AUTHORITY_KEY"),
            authority_kid=g("PE_DEMO_SEED_AUTHORITY_KID"),
            jwt_private_key_path=g("PE_DEMO_SEED_JWT_PRIVATE_KEY"),
            redis_url=g("PE_DEMO_SEED_REDIS_URL"),
            state_dir=g("PE_DEMO_SEED_STATE_DIR") or str(Path.home() / ".local" / "share" / "pe-demo-seed"),
            weespas_python=g("PE_DEMO_SEED_WEESPAS_PYTHON"),
            commerce_python=g("PE_DEMO_SEED_COMMERCE_PYTHON"),
            twin_python=g("PE_DEMO_SEED_TWIN_PYTHON"),
            commerce_migration_url=g("PE_DEMO_SEED_COMMERCE_MIGRATION_DATABASE_URL"),
            commerce_migration_set_role=g("PE_DEMO_SEED_COMMERCE_MIGRATION_SET_ROLE") or "commerce_owner",
            twin_worker_url=g("PE_DEMO_SEED_TWIN_WORKER_DATABASE_URL"),
            twin_migration_url=g("PE_DEMO_SEED_TWIN_MIGRATION_DATABASE_URL"),
            commerce_references_url=g("PE_DEMO_SEED_COMMERCE_REFERENCES_DATABASE_URL"),
            standing_development=g("PE_DEMO_SEED_STANDING_DEVELOPMENT") == "1",
        )

    def described(self) -> dict:
        """For reports: which settings are present — never a secret's value."""
        return {"weespas_url": bool(self.weespas_url), "commerce_url": bool(self.commerce_url),
                "twin_url": bool(self.twin_url), "allow": self.allow, "password": bool(self.password),
                "authority_key": bool(self.authority_key_path), "authority_kid": self.authority_kid or None,
                "jwt_private_key": bool(self.jwt_private_key_path), "redis_url": bool(self.redis_url),
                "commerce_migration_url": bool(self.commerce_migration_url),
                "commerce_migration_set_role": self.commerce_migration_set_role or None,
                "twin_worker_url": bool(self.twin_worker_url), "twin_migration_url": bool(self.twin_migration_url),
                "commerce_references_url": bool(self.commerce_references_url),
                "standing_development": self.standing_development}


def _password(env: Mapping[str, str]) -> str:
    """PE_DEMO_SEED_PASSWORD, or the first line of PE_DEMO_SEED_PASSWORD_FILE (owner-only file, outside git)."""
    value = env.get("PE_DEMO_SEED_PASSWORD") or ""
    path = (env.get("PE_DEMO_SEED_PASSWORD_FILE") or "").strip()
    if not value and path:
        p = Path(path)
        mode = p.stat().st_mode
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise ConfigError("PE_DEMO_SEED_PASSWORD_FILE must be readable by its owner only (chmod 600)")
        value = p.read_text(encoding="utf-8").splitlines()[0] if p.stat().st_size else ""
    return value


def check_password(password: str) -> None:
    """The same bounds as Weespas sign-up (schemas/auth.py RegisterRequest: 8–128 characters, no NUL)."""
    if not password:
        raise ConfigError("PE_DEMO_SEED_PASSWORD (or PE_DEMO_SEED_PASSWORD_FILE) is required to create accounts")
    if not 8 <= len(password) <= 128 or "\x00" in password:
        raise ConfigError("PE_DEMO_SEED_PASSWORD must be 8–128 characters without NUL (the Weespas sign-up rule)")


def check_batch(n: int) -> int:
    if not 1 <= n <= MAX_BATCH:
        raise ConfigError(f"--batch-size must be 1..{MAX_BATCH}")
    return n


def check_threads(n: int) -> int:
    if not 1 <= n <= MAX_THREADS:
        raise ConfigError(f"--threads must be 1..{MAX_THREADS}")
    return n


def check_workers(n: int) -> int:
    if not 1 <= n <= MAX_WORKERS:
        raise ConfigError(f"--workers must be 1..{MAX_WORKERS}")
    return n
