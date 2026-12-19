"""Legacy-schema compatibility of the Weespas migration history, on real PostgreSQL (finding B1 of
docs/production-readiness/DATABASE_REMEDIATION_REPORT.md; weespas/scripts/legacy_adoption.py).

The database: a SYNTHETIC copy of the observed `commercial` development database's SHAPE and
CARDINALITIES (tests/postgres/legacy_fixture.py — 9 tables, 657 rows, valid relationships, no real
data), which predates the baseline schema that the first Alembic revision assumes.

Proven here:
  * the defect: the documented procedure (`alembic stamp 25fdd2cab350 && alembic upgrade head`) fails
    on it, and the failure rolls back completely; c9d0e1f2a3b4 now names the cause and the remedy;
  * the repair: `db_migrate adopt-legacy` — in the full production role model (provisioned roles,
    migrator → SET ROLE owner) — reaches the head (c1d2e3f4a5b6); every one of the 657 records is preserved with
    its id and every original non-secret value; every foreign-key relationship still holds; the only
    data change is the counted OTP scrub; the schema then matches 100 % of the model metadata; the
    privilege audit is clean; the application starts in production verify mode as its runtime role;
  * a partially initialised legacy shape adopts too; repeated `status` is stable;
  * induced failures fail closed: a migration failing mid-chain, a lock that cannot be acquired
    within MIGRATION_LOCK_TIMEOUT, an unknown intermediate state, a wrong --database — each leaves the
    database exactly as it was.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from PE.ops.db import privileges as P

from . import legacy_fixture as LF
from .test_migration_upgrade import _import_root

HEAD = "f4a5b6c7d8e9"          # platform memos follow the shop floor (e3f4a5b6c7d8, M12 / WP-C12)
BASELINE = "25fdd2cab350"


def _env(url: str, **extra) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ALEMBIC_", "DATABASE_SCHEMA", "MIGRATION_"))}
    env.update({"PYTHONPATH": _import_root(), "PYTHONDONTWRITEBYTECODE": "1", "SECRET_KEY": secrets.token_urlsafe(48),
                "APP_ENV": "test", "DATABASE_URL": url, "ALEMBIC_DATABASE_URL": url,
                "LEGACY_STORE_FENCE_ON_STARTUP": "false", "COOKIE_SECURE": "false"})
    env.update(extra)
    return env


def _run(args: list[str], env: dict, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *args], env=env, capture_output=True, text=True, timeout=timeout,
                          cwd=str(Path(_import_root()) / "PE" / "weespas"))


def _migrate(url: str, *args: str, **extra) -> subprocess.CompletedProcess:
    return _run(["-m", "PE.weespas.scripts.db_migrate", *args], _env(url, **extra))


def _schema_state(url: str) -> dict:
    """Everything a failed run must leave untouched: tables, columns (+types), constraints, indexes,
    triggers, enum types, the alembic stamp — and the data (fingerprints)."""
    from PE.weespas.scripts import legacy_adoption as LA
    eng = create_engine(url)
    with eng.connect() as c:
        cols = sorted(map(tuple, c.execute(text(
            "SELECT table_name, column_name, data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = 'public'"))))
        cons = sorted(r[0] for r in c.execute(text(
            "SELECT conname FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace WHERE n.nspname='public'")))
        idx = sorted(r[0] for r in c.execute(text("SELECT indexname FROM pg_indexes WHERE schemaname='public'")))
        trg = sorted(r[0] for r in c.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")))
        types = sorted(r[0] for r in c.execute(text(
            "SELECT t.typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname='public' AND t.typtype = 'e'")))
        fp = LA.fingerprint(c)
    eng.dispose()
    return {"columns": cols, "constraints": cons, "indexes": idx, "triggers": trg, "enums": types, "data": fp}


@pytest.fixture
def legacy_db(pg_cluster):
    """A fresh database holding the observed legacy shape; yields (name, url)."""
    created = []

    def make(variant: str = "observed"):
        name = "legacy_" + uuid.uuid4().hex[:10]
        pg_cluster.admin(f"CREATE DATABASE {name}")
        created.append(name)
        url = pg_cluster.url(name)
        LF.build(url, variant)
        return name, url
    yield make
    for name in created:
        pg_cluster.admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


# ---- the fixture is what it claims to be -------------------------------------------------------

def test_the_fixture_reproduces_the_observed_legacy_database(legacy_db):
    _, url = legacy_db()
    eng = create_engine(url)
    with eng.connect() as c:
        assert LF.counts(c) == LF.OBSERVED_COUNTS
        assert sum(LF.counts(c).values()) == 657
        tables = {r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))}
        assert tables == set(LF.OBSERVED_COUNTS)                      # 9 tables, no alembic_version
        user_cols = {r[0] for r in c.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name='users'"))}
        assert not user_cols & set(LF.PENDING_COLUMNS)              # the evidence: pending_* absent
        rel = LF.relationship_report(c)
        assert all(v["orphans"] == 0 for v in rel.values()), rel
        assert {k: v["linked"] for k, v in rel.items()} == LF.LINKED  # 100 % of tested FKs valid, non-vacuous
        # Nothing real: every contact value is synthetic.
        assert c.execute(text("SELECT count(*) FROM users WHERE email NOT LIKE '%@example.invalid'")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM property_images WHERE url NOT LIKE 'https://media.example.invalid/%'")).scalar() == 0
    eng.dispose()


# ---- the defect --------------------------------------------------------------------------------

def test_the_documented_procedure_fails_on_the_legacy_shape_and_rolls_back(legacy_db):
    """`alembic stamp <baseline>; alembic upgrade head` — what the baseline revision expects an
    operator to do — cannot work on a database older than the baseline."""
    _, url = legacy_db()
    r = _run(["-m", "alembic", "stamp", BASELINE], _env(url))
    assert r.returncode == 0, r.stderr[-2000:]
    before = _schema_state(url)
    r = _run(["-m", "alembic", "upgrade", "head"], _env(url))
    assert r.returncode != 0
    assert "user_sessions" in r.stderr                              # b2c3d4e5f6a7's FK target is absent
    assert _schema_state(url) == before                             # one transaction: nothing kept


def test_c9d0_names_the_missing_columns_and_the_remedy(legacy_db):
    """On the partially-initialised shape that has user_sessions (so the chain reaches c9d0e1f2a3b4)
    but is forced to lack the pending-contact columns, the revision refuses with the cause instead of
    an UndefinedColumn, and the whole upgrade rolls back."""
    _, url = legacy_db("partial")
    eng = create_engine(url)
    with eng.begin() as c:
        for col in LF.PENDING_COLUMNS:
            c.execute(text(f'ALTER TABLE users DROP COLUMN "{col}"'))
        for name, ddl in (("notify_inquiries_sms", "BOOLEAN NOT NULL DEFAULT TRUE"),
                          ("notify_inquiries_email", "BOOLEAN NOT NULL DEFAULT FALSE"),
                          ("notify_digest_email", "BOOLEAN NOT NULL DEFAULT FALSE"),
                          ("notify_push", "BOOLEAN NOT NULL DEFAULT FALSE"), ("default_radius_km", "INTEGER DEFAULT 10"),
                          ("preferred_listing_type", "VARCHAR(16)"), ("language", "VARCHAR(8) DEFAULT 'en'")):
            c.execute(text(f"ALTER TABLE users ADD COLUMN {name} {ddl}"))
        md = LF._metadata()
        for t in md.sorted_tables:                                  # every OTHER baseline table present
            if t.name in ("property_view_events", "search_logs", "property_dismissals", "saved_searches",
                          "role_applications"):
                t.create(c)
    eng.dispose()
    assert _run(["-m", "alembic", "stamp", BASELINE], _env(url)).returncode == 0
    before = _schema_state(url)
    r = _run(["-m", "alembic", "upgrade", "head"], _env(url))
    assert r.returncode != 0
    assert "c9d0e1f2a3b4: users lacks the baseline column(s) pending_phone" in r.stderr
    assert "adopt-legacy" in r.stderr
    assert _schema_state(url) == before
    # db_migrate's own upgrade refuses BEFORE running anything, naming the gap.
    r = _migrate(url, "upgrade")
    assert r.returncode == 2 and "lacks baseline column(s) pending_contact_expires_at" in r.stderr
    assert _schema_state(url) == before


# ---- the repair, in the production role model ---------------------------------------------------

def _provisioned_legacy(pg_cluster, legacy_db, variant="observed"):
    name, url = legacy_db(variant)
    tag = uuid.uuid4().hex[:6]
    model = P.WEESPAS.with_prefix(f"l{tag}_")
    eng = create_engine(url)
    with eng.begin() as c:
        P.provision(c, model, log=lambda *_: None)
    eng.dispose()
    mig = f"postgresql+psycopg2://{model.migrator}@127.0.0.1:{pg_cluster.port}/{name}"
    return name, url, model, mig, f"l{tag}_"


def _drop_roles(pg_cluster, model):
    for role in reversed(model.all_roles):
        pg_cluster.admin(f"DROP ROLE IF EXISTS {role}")


def test_adopt_legacy_reaches_head_and_preserves_every_record(pg_cluster, legacy_db):
    name, url, model, mig, prefix = _provisioned_legacy(pg_cluster, legacy_db)
    try:
        eng = create_engine(url)
        with eng.connect() as c:
            snap_before = LF.business_snapshot(c)
            otp_before = c.execute(text("SELECT count(*) FROM users WHERE otp_code IS NOT NULL "
                                        "OR otp_expires_at IS NOT NULL")).scalar()
            otp_ids = {r[0] for r in c.execute(text("SELECT id FROM users WHERE otp_code IS NOT NULL "
                                                     "OR otp_expires_at IS NOT NULL"))}
        assert otp_before == 3 and otp_ids == set(LF.OTP_USERS)

        r = _migrate(mig, "adopt-legacy", "--database", name, "--prefix", prefix,
                     APP_ENV="production", ALEMBIC_SET_ROLE=model.owner)
        assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-4000:]
        assert "adopt-legacy: OK" in r.stdout
        report = json.loads(r.stdout[r.stdout.index("{"): r.stdout.rindex("}") + 1])
        assert report["revision"] == HEAD
        assert report["rows_preserved"] == LF.OBSERVED_COUNTS and report["rows_total"] == 657
        assert report["otp_scrub"]["before"]["otp_code"] == 2 and report["otp_scrub"]["before"]["otp_expires_at"] == 3
        assert not any(report["otp_scrub"]["after"].values())
        assert set(report["plan"]["tables_to_create"]) == {"favorites", "property_dismissals", "property_view_events",
                                                           "role_applications", "saved_searches", "search_logs",
                                                           "user_roles", "user_sessions"}

        with eng.connect() as c:
            assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
            # 657 records: same ids, same counts, nothing deleted or added.
            assert LF.counts(c) == LF.OBSERVED_COUNTS
            snap_after = LF.business_snapshot(c)
            for t, b in snap_before.items():
                a = snap_after[t]
                assert set(a["rows"]) == set(b["rows"]), t              # ids preserved
                for rid, row in b["rows"].items():                       # every original non-secret value
                    assert {k: a["rows"][rid][k] for k in b["columns"]} == row, (t, rid)
            # Relationships still hold, and are enforced by the constraints the models declare.
            rel = LF.relationship_report(c)
            assert all(v["orphans"] == 0 for v in rel.values()) and \
                {k: v["linked"] for k, v in rel.items()} == LF.LINKED
            # The intentional scrub, exactly: only these three rows, only these columns.
            assert c.execute(text("SELECT count(*) FROM users WHERE otp_code IS NOT NULL OR otp_expires_at IS NOT NULL")).scalar() == 0
            # The explicit schema transition: new columns with the models' defaults for existing rows.
            assert c.execute(text("SELECT count(*) FROM users WHERE notify_inquiries_sms AND NOT notify_push "
                                  "AND language = 'en' AND default_radius_km = 10 AND auth_epoch = 0 "
                                  "AND phone_verified_at IS NULL AND pending_phone IS NULL")).scalar() == 14
            assert c.execute(text("SELECT count(*) FROM properties WHERE verification_status = 'pending'")).scalar() == 109
            # 100 % of the model metadata compared, zero findings.
            from PE.weespas.core.schema_check import _metadata, schema_findings
            stats: dict = {}
            assert schema_findings(c, stats=stats) == []
            md = _metadata()
            assert stats == {"tables_checked": len(md.sorted_tables),
                             "columns_checked": sum(len(t.columns) for t in md.sorted_tables)}
            assert P.audit(c, model) == []
            # The integrity guards exist and are enabled (the migrations made them, as the owner).
            assert P._guard_findings(c, model.guards, "public", owner=model.owner) == []
        eng.dispose()

        # The application starts as in production, as its RUNTIME role, on the adopted database.
        app_url = f"postgresql+psycopg2://{model.readwrite[0]}@127.0.0.1:{pg_cluster.port}/{name}"
        code = ("from PE.weespas.core.database import engine\n"
                "from PE.weespas.core.schema_check import verify_database\n"
                "verify_database(engine); print('VERIFIED')\n")
        from .conftest import assertion_env                  # M7: the API's own document-assertion key
        r = _run(["-c", code], _env(app_url, APP_ENV="production", DATABASE_SCHEMA_STARTUP="verify", **assertion_env()))
        assert r.returncode == 0 and "VERIFIED" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]

        # Repeated status checks after the upgrade: stable, compliant, read-only.
        outs = []
        for _ in range(2):
            r = _migrate(mig, "status", "--prefix", prefix, APP_ENV="production", ALEMBIC_SET_ROLE=model.owner)
            assert r.returncode == 0 and "status: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]
            outs.append(r.stdout)
        assert outs[0] == outs[1] and f"database revision {HEAD}; this release {HEAD}" in outs[0]
        # A second adoption is refused (the database is now under Alembic) and changes nothing.
        before = _schema_state(url)
        r = _migrate(mig, "adopt-legacy", "--database", name, "--prefix", prefix,
                     APP_ENV="production", ALEMBIC_SET_ROLE=model.owner)
        assert r.returncode == 2 and "already under Alembic" in r.stderr
        assert _schema_state(url) == before
        # And `upgrade` is a clean no-op on it.
        r = _migrate(mig, "upgrade", "--prefix", prefix, APP_ENV="production", ALEMBIC_SET_ROLE=model.owner)
        assert r.returncode == 0 and "upgrade: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]
    finally:
        pg_cluster.admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        _drop_roles(pg_cluster, model)


def test_a_partially_initialised_legacy_schema_adopts(legacy_db):
    name, url = legacy_db("partial")
    eng = create_engine(url)
    with eng.connect() as c:
        snap_before = LF.business_snapshot(c)
    r = _migrate(url, "adopt-legacy", "--database", name, "--dry-run")
    assert r.returncode == 0 and "dry run: nothing was changed" in r.stdout
    plan = json.loads(r.stdout[r.stdout.index("{"): r.stdout.rindex("}") + 1])["plan"]
    assert "user_sessions" not in plan["tables_to_create"] and "users.pending_phone" not in plan["columns_to_add"]
    assert "users.notify_inquiries_sms (existing rows: true)" in plan["columns_to_add"]
    with eng.connect() as c:
        assert not c.execute(text("SELECT to_regclass('alembic_version')")).scalar()   # the dry run changed nothing
    r = _migrate(url, "adopt-legacy", "--database", name)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    with eng.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
        assert c.execute(text("SELECT count(*) FROM user_sessions")).scalar() == 3
        assert c.execute(text("SELECT count(*) FROM favorites")).scalar() == 1
        snap_after = LF.business_snapshot(c)
        for t, b in snap_before.items():
            assert {rid: {k: v for k, v in snap_after[t]["rows"][rid].items() if k in b["columns"]}
                    for rid in b["rows"]} == b["rows"]
    eng.dispose()


# ---- induced failures fail closed ------------------------------------------------------------------

def test_a_failure_inside_the_chain_rolls_everything_back(legacy_db):
    """A conflicting object (an index that a later revision creates) makes a1b2c3d4e5f6 fail AFTER the
    adoption DDL and the first revision ran: the single transaction leaves nothing behind."""
    name, url = legacy_db()
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("CREATE INDEX ix_payment_intent_status ON users (name)"))
    eng.dispose()
    before = _schema_state(url)
    r = _migrate(url, "adopt-legacy", "--database", name)
    assert r.returncode == 2
    assert "rolled back, nothing changed" in r.stderr and "ix_payment_intent_status" in r.stderr
    assert _schema_state(url) == before                         # no table, column, stamp or row changed


def test_lock_acquisition_is_bounded(legacy_db):
    """A long transaction holding a lock on users: adoption gives up after MIGRATION_LOCK_TIMEOUT and
    rolls back, instead of queueing every user query behind its ACCESS EXCLUSIVE request."""
    name, url = legacy_db()
    before = _schema_state(url)
    holder = create_engine(url)
    conn = holder.connect()
    conn.execute(text("BEGIN"))
    conn.execute(text("SELECT count(*) FROM users"))           # ACCESS SHARE until the transaction ends
    try:
        t0 = time.monotonic()
        r = _migrate(url, "adopt-legacy", "--database", name, MIGRATION_LOCK_TIMEOUT="1s")
        waited = time.monotonic() - t0
    finally:
        conn.execute(text("ROLLBACK"))
        conn.close()
        holder.dispose()
    assert r.returncode == 2 and "lock timeout" in r.stderr.lower(), r.stderr[-2000:]
    assert waited < 60
    assert _schema_state(url) == before


def test_unknown_or_unintended_targets_are_refused(pg_cluster, legacy_db):
    name, url = legacy_db()
    before = _schema_state(url)
    # wrong --database (a mis-set URL): refused before anything
    r = _migrate(url, "adopt-legacy", "--database", "some_other_db")
    assert r.returncode == 2 and "confirmed for 'some_other_db'" in r.stderr
    # no --database at all
    r = _migrate(url, "adopt-legacy")
    assert r.returncode == 2 and "--database" in r.stderr
    assert _schema_state(url) == before
    # a migration-created table already present without a stamp: an unknown intermediate state
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE notifications (id varchar PRIMARY KEY)"))
    eng.dispose()
    r = _migrate(url, "adopt-legacy", "--database", name)
    assert r.returncode == 2 and "unknown intermediate state" in r.stderr
    # an empty database is not a legacy database
    empty = "empty_" + uuid.uuid4().hex[:8]
    pg_cluster.admin(f"CREATE DATABASE {empty}")
    try:
        r = _migrate(pg_cluster.url(empty), "adopt-legacy", "--database", empty)
        assert r.returncode == 2 and "not a Weespas legacy database" in r.stderr
    finally:
        pg_cluster.admin(f"DROP DATABASE IF EXISTS {empty} WITH (FORCE)")


def test_an_incompatible_column_type_is_refused_not_converted(legacy_db):
    name, url = legacy_db()
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("ALTER TABLE properties ALTER COLUMN bedrooms TYPE varchar(8) USING bedrooms::text"))
    eng.dispose()
    before = _schema_state(url)
    r = _migrate(url, "adopt-legacy", "--database", name)
    assert r.returncode == 2 and "properties.bedrooms is stored as character varying(8)" in r.stderr
    assert _schema_state(url) == before


def test_the_contract_lists_match_the_migration_files():
    """MIGRATION_CREATED_TABLES / MIGRATION_ADDED_COLUMNS are what the revisions really create / add
    (read from the migration sources), so the baseline contract can never drift from the history."""
    import re
    from PE.weespas.scripts import legacy_adoption as LA
    versions = Path(_import_root()) / "PE" / "weespas" / "migrations" / "versions"
    created, added = set(), set()
    for f in versions.glob("*.py"):
        src = f.read_text()
        created |= set(re.findall(r"op\.create_table\(\s*'([a-z_]+)'", src))
        for m in re.finditer(r"op\.add_column\(\s*'([a-z_]+)',\s*sa\.Column\('([a-z_]+)'", src):
            added.add((m.group(1), m.group(2)))
    assert created == set(LA.MIGRATION_CREATED_TABLES)
    legacy_added = {(t, c) for t, c in added if t not in LA.MIGRATION_CREATED_TABLES}
    assert legacy_added == set(LA.MIGRATION_ADDED_COLUMNS)
    assert len(LA.baseline_tables()) == 17
