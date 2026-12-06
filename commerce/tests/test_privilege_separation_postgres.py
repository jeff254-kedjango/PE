"""Commerce under the PostgreSQL privilege model (ops/db/privileges.py COMMERCE), on a real server.

Commerce used to build and alter its schema at every start-up as its application role (create_all
plus ~60 additive ALTER / CREATE INDEX statements), so that role had to OWN every table — and could
equally rewrite or truncate the hash-chained order event log and the receipts. Proven here:

  * install: a provisioned database (roles + PostGIS by a superuser) installed by the migration
    process (scripts/db_migrate.py apply, as commerce_migrator → SET ROLE commerce_owner) is
    compliant, and every object belongs to the NOLOGIN owner;
  * the prohibited-operation matrix as the runtime and backup roles: no DDL, no TRUNCATE, no UPDATE /
    DELETE of order_events / receipts, no role escalation — each refused with SQLSTATE 42501;
  * production start-up (DATABASE_SCHEMA_STARTUP=verify) serves as commerce_app and refuses a
    superuser, the migrator, or a schema missing a column; the migration process refuses to run
    without its own credential;
  * upgrade: a database built and filled by the previous release (git 5653671) under the old
    single-role model moves into the model with its data intact.

The everyday workflows are proven by the whole suite itself: with COMMERCE_TEST_DB=postgres every
test runs AS the runtime role (tests/conftest.py).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, OperationalError

from PE.ops.db import privileges as P

from .test_schema_postgis import _PG_URL, _SEED, _admin, _current_root, _data, _extract, _run as _run_release

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

_FAKE_PEM = "-----BEGIN PUBLIC KEY-----\\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE\\n-----END PUBLIC KEY-----"


class Sep:
    def __init__(self, name: str, model: P.RoleModel):
        self.name, self.model = name, model

    def url(self, role: str | None = None) -> str:
        u = make_url(_PG_URL).set(database=self.name)
        return (u.set(username=role, password=None) if role else u).render_as_string(hide_password=False)

    @property
    def app(self) -> str:
        return self.model.readwrite[0]


def _env(sep: Sep, **extra) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMMERCE_MIGRATION", "DATABASE_SCHEMA"))}
    env.update({"PYTHONPATH": _current_root(), "PYTHONDONTWRITEBYTECODE": "1", "COMMERCE_ENV": "production",
                "DATABASE_URL": sep.url(sep.app), "COMMERCE_JWT_PUBLIC_KEY_INLINE": _FAKE_PEM,
                "WEESPAS_INTROSPECTION_SECRET": "x" * 40, "SESSION_AUTHORITY_MODE": "required"})
    env.update(extra)
    return env


def _py(args: list[str], env: dict) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as cwd:
        return subprocess.run([sys.executable, *args], env=env, cwd=cwd, capture_output=True, text=True,
                              timeout=300)


def _migrate(sep: Sep, *, url: str | None = None, extra_args=(), **env) -> subprocess.CompletedProcess:
    prefix = sep.model.owner[: -len(P.COMMERCE.owner)]
    return _py(["-m", "PE.commerce.scripts.db_migrate", "apply", "--prefix", prefix, *extra_args],
               _env(sep, COMMERCE_MIGRATION_DATABASE_URL=url or sep.url(sep.model.migrator), **env))


def _drop(sep: Sep, *extra_roles: str) -> None:
    _admin(f"DROP DATABASE IF EXISTS {sep.name} WITH (FORCE)")
    for role in (*extra_roles, *reversed(sep.model.all_roles)):
        _admin(f"DROP ROLE IF EXISTS {role}")


def _provisioned(owner_of_db: str | None = None) -> Sep:
    tag = uuid.uuid4().hex[:8]
    sep = Sep(f"cps_{tag}", P.COMMERCE.with_prefix(f"c{tag}_"))
    _admin(f"CREATE DATABASE {sep.name}" + (f" OWNER {owner_of_db}" if owner_of_db else ""))
    return sep


_AUTHORITY: dict = {}


def _principal(sep: Sep, sub: str):
    """The tenant scope of `sub` on `sep` as the API binds it: with the session authority's assertion — signed here
    by the key _provision registered in THIS database (the suite-wide harness key is not registered in it)."""
    from PE.commerce.core import tenancy
    from PE.ops.db import assertions as A
    return tenancy.principal_scope(sub, _AUTHORITY[sep.name].mint(
        audience=A.AUD_COMMERCE, purpose="tenant", subject=sub, cnf=A.process_presenter().jwk()))


def _provision(sep: Sep, **kw) -> None:
    """Provision as production does — the role model, the verifier (pe_auth) — and register the session authority's
    PUBLIC key for this database (M7 security hardening: python -m PE.ops.db assertion-key-register --profile
    commerce-tenant). Without a key in force for commerce_app, production start-up refuses."""
    from PE.ops.db import assertions as A
    eng = create_engine(sep.url())
    with eng.begin() as c:
        P.provision(c, sep.model, log=lambda *_: None, **kw)
        if not c.execute(text("SELECT 1 FROM pe_auth.issuer_key WHERE kid = :k"), {"k": f"auth-{sep.name}"}).first():
            _signer, public = A.generate_signer(f"auth-{sep.name}", A.ISSUER_AUTHORITY)
            _AUTHORITY[sep.name] = _signer           # this database's stand-in for the session authority
            A.register_key(c, kid=f"auth-{sep.name}", issuer=A.ISSUER_AUTHORITY, audience=A.AUD_COMMERCE,
                           public_pem=public, purposes=["tenant"], presenters=[sep.model.readwrite[0]])
    eng.dispose()


@pytest.fixture(scope="module")
def installed():
    sep = _provisioned()
    _provision(sep)
    r = _migrate(sep)
    assert r.returncode == 0 and "apply: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]
    yield sep
    _drop(sep)


def test_an_installed_database_complies_with_the_model(installed):
    eng = create_engine(installed.url())
    with eng.connect() as c:
        assert P.audit(c, installed.model) == []
        owners = {r[0] for r in c.execute(text("""
            SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relkind IN ('r','S') AND c.relname <> 'spatial_ref_sys'"""))}
        assert owners == {installed.model.owner}
        assert c.execute(text("SELECT count(*) FROM neighbourhoods")).scalar() > 0      # the seed ran
    eng.dispose()
    e = create_engine(installed.url(installed.app))
    with e.connect() as c:
        assert P.runtime_self_check(c, append_only=installed.model.append_only) == []
    e.dispose()
    e = create_engine(installed.url(installed.model.backup))
    with e.connect() as c:
        assert P.backup_self_check(c) == []
        # PostGIS's spatial_ref_sys (extension member, dumped by pg_dump via its config filter) is
        # readable through PostGIS's own PUBLIC grant; nothing else outside the model's grants.
        assert c.execute(text("SELECT count(*) > 0 FROM spatial_ref_sys")).scalar() is True
        assert c.execute(text("SELECT rolbypassrls, rolinherit FROM pg_roles WHERE rolname = current_user")).one() \
            == (True, False)
        assert c.execute(text("""SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
                                 WHERE r.rolname = current_user""")).scalar() == 0
    e.dispose()


MATRIX = [
    ("update-order-events", "UPDATE order_events SET actor = actor"),
    ("delete-order-events", "DELETE FROM order_events"),
    ("truncate-order-events", "TRUNCATE order_events CASCADE"),
    ("update-receipts", "UPDATE receipts SET gross_cents = gross_cents"),
    ("delete-receipts", "DELETE FROM receipts"),
    ("truncate-receipts", "TRUNCATE receipts CASCADE"),
    # M7 / WP-C7: the attribution log of business and shop-location identity is append-only too.
    ("update-business-identity-events", "UPDATE business_identity_events SET actor = actor"),
    ("delete-business-identity-events", "DELETE FROM business_identity_events"),
    ("truncate-business-identity-events", "TRUNCATE business_identity_events CASCADE"),
    ("truncate-businesses", "TRUNCATE businesses CASCADE"),
    ("truncate-orders", "TRUNCATE orders CASCADE"),
    ("add-trigger", "CREATE TRIGGER evil BEFORE INSERT ON receipts FOR EACH ROW EXECUTE FUNCTION suppress_redundant_updates_trigger()"),
    ("alter-table", "ALTER TABLE listings ADD COLUMN evil integer"),
    ("alter-table-owner", "ALTER TABLE receipts OWNER TO CURRENT_USER"),
    ("drop-table", "DROP TABLE receipts CASCADE"),
    ("drop-index", "DROP INDEX uq_orders_open_per_buyer_listing"),
    ("create-table", "CREATE TABLE public.evil (id integer)"),
    ("create-schema", "CREATE SCHEMA evil"),
    ("create-temp-table", "CREATE TEMP TABLE evil (id integer)"),
    ("create-extension", "CREATE EXTENSION IF NOT EXISTS hstore"),
    ("alter-schema", "ALTER SCHEMA public OWNER TO CURRENT_USER"),
    ("set-role-owner", "SET ROLE {owner}"),
    ("set-role-migrator", "SET ROLE {migrator}"),
    ("session-authorization", "SET SESSION AUTHORIZATION {owner}"),
    ("grant-owner-to-self", "GRANT {owner} TO CURRENT_USER"),
    ("alter-self-superuser", "ALTER ROLE CURRENT_USER SUPERUSER"),
    ("create-role", "CREATE ROLE evil"),
    ("create-database", "CREATE DATABASE evil"),
    ("replica-mode", "SET session_replication_role = replica"),
    ("default-privileges", "ALTER DEFAULT PRIVILEGES FOR ROLE {owner} GRANT ALL ON TABLES TO CURRENT_USER"),
    ("copy-to-file", "COPY listings TO '/tmp/pe_commerce_probe'"),
]


@pytest.mark.parametrize("kind", ("app", "backup"))
@pytest.mark.parametrize("case, stmt", MATRIX, ids=[m[0] for m in MATRIX])
def test_a_non_owner_credential_cannot(installed, kind, case, stmt):
    role = installed.app if kind == "app" else installed.model.backup
    eng = create_engine(installed.url(role), isolation_level="AUTOCOMMIT")
    try:
        with pytest.raises(DBAPIError) as exc:
            with eng.connect() as c:
                c.exec_driver_sql(stmt.format(owner=installed.model.owner, migrator=installed.model.migrator))
        assert exc.value.orig.pgcode == "42501", (stmt, exc.value.orig.pgcode, str(exc.value.orig))
    finally:
        eng.dispose()


_BOOT = """
    import sys
    from fastapi.testclient import TestClient
    try:
        from PE.commerce.main import app
        with TestClient(app) as c:
            print("BOOT", c.get("/health").status_code)
    except Exception as exc:
        print("REFUSED " + type(exc).__name__ + ": " + str(exc))
        sys.exit(3)
"""


def test_production_start_up_serves_as_the_runtime_role(installed):
    r = _py(["-c", textwrap.dedent(_BOOT)], _env(installed))
    assert r.returncode == 0 and "BOOT 200" in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]


def test_production_start_up_refuses_without_a_session_authority_key_in_force(installed):
    """M7 security hardening: the tenant principal is the session authority's database assertion. With the authority's
    key revoked (or never registered), no request could open its own rows: production start-up refuses, by name."""
    from PE.ops.db import assertions as A
    eng = create_engine(installed.url())
    try:
        with eng.begin() as c:
            assert A.revoke_key(c, f"auth-{installed.name}", "test: refused start-up")
        r = _py(["-c", textwrap.dedent(_BOOT)], _env(installed))
        assert r.returncode == 3 and "REFUSED DatabaseNotReady" in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]
        assert "no issuer key in force for pe-db:commerce purpose tenant" in r.stdout, r.stdout[-2000:]
    finally:
        with eng.begin() as c:                                 # a new key (a revocation is final): the fixture serves again
            _signer, public = A.generate_signer(f"auth2-{installed.name}", A.ISSUER_AUTHORITY)
            _AUTHORITY[installed.name] = _signer
            A.register_key(c, kid=f"auth2-{installed.name}", issuer=A.ISSUER_AUTHORITY, audience=A.AUD_COMMERCE,
                           public_pem=public, purposes=["tenant"], presenters=[installed.model.readwrite[0]])
        eng.dispose()


@pytest.mark.parametrize("who, expect", [("superuser", "has SUPERUSER"), ("migrator", "can SET ROLE")])
def test_production_start_up_refuses_a_privileged_credential(installed, who, expect):
    url = installed.url() if who == "superuser" else installed.url(installed.model.migrator)
    r = _py(["-c", textwrap.dedent(_BOOT)], _env(installed, DATABASE_URL=url))
    assert r.returncode == 3 and "REFUSED DatabaseNotReady" in r.stdout and expect in r.stdout, r.stdout[-2000:]


def test_production_refuses_create_mode_and_a_migration_without_its_credential(installed):
    r = _py(["-c", "import PE.commerce.core.config"], _env(installed, DATABASE_SCHEMA_STARTUP="create"))
    assert r.returncode != 0 and "DATABASE_SCHEMA_STARTUP=create is refused" in r.stderr
    r = _py(["-m", "PE.commerce.scripts.db_migrate", "apply"], _env(installed))
    assert r.returncode == 2 and "COMMERCE_MIGRATION_DATABASE_URL is not set" in r.stderr
    # The runtime credential offered as the migration credential cannot become the owner.
    r = _migrate(installed, url=installed.url(installed.app))
    assert r.returncode == 2 and "permission denied to set role" in r.stderr, r.stderr[-2000:]


def test_production_start_up_refuses_an_incomplete_schema():
    sep = _provisioned()
    try:
        _provision(sep)
        assert _migrate(sep).returncode == 0
        mig = create_engine(sep.url(sep.model.migrator))
        with mig.begin() as c:
            c.exec_driver_sql(f"SET ROLE {sep.model.owner}")
            c.exec_driver_sql("ALTER TABLE shops DROP COLUMN handle")
        mig.dispose()
        r = _py(["-c", textwrap.dedent(_BOOT)], _env(sep))
        assert r.returncode == 3 and "table shops lacks column(s) handle" in r.stdout, r.stdout[-2000:]
        r = _migrate(sep)                                     # the migration process repairs it
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        r = _py(["-c", textwrap.dedent(_BOOT)], _env(sep))
        assert r.returncode == 0 and "BOOT 200" in r.stdout
    finally:
        _drop(sep)


def test_a_previous_release_database_moves_into_the_model(tmp_path):
    tag = uuid.uuid4().hex[:8]
    legacy = f"clegacy_{tag}"
    _admin(f"CREATE ROLE {legacy} LOGIN")
    sep = _provisioned(owner_of_db=legacy)
    try:
        # PostGIS pre-provisioned by a superuser (the documented production path); then the old
        # release boots AS its application role, which builds and owns every table.
        su = create_engine(sep.url(), isolation_level="AUTOCOMMIT")
        with su.connect() as c:
            c.exec_driver_sql("CREATE EXTENSION postgis")
        su.dispose()
        root = _extract("5653671", tmp_path / "m2")
        legacy_url = sep.url(legacy)
        _run_release(root, legacy_url, "from PE.commerce.core.database import create_tables; create_tables()")
        _run_release(root, legacy_url, _SEED)
        before = _data(sep.url())
        _provision(sep, legacy_roles=[legacy])
        lg = create_engine(legacy_url)
        with lg.begin() as c:                          # the old release keeps serving DML…
            c.exec_driver_sql("UPDATE listings SET stock_qty = stock_qty")
        with pytest.raises(DBAPIError) as exc:         # …but cannot run its boot DDL any more
            with lg.begin() as c:
                c.exec_driver_sql("ALTER TABLE listings ADD COLUMN IF NOT EXISTS description TEXT")
        assert exc.value.orig.pgcode == "42501"
        lg.dispose()
        r = _migrate(sep, extra_args=("--legacy-role", legacy))
        assert r.returncode == 0 and "apply: OK" in r.stdout, r.stdout[-3000:] + r.stderr[-3000:]
        assert _data(sep.url()) == before
        eng = create_engine(sep.url())
        with eng.begin() as c:
            P.retire_legacy(c, sep.model, [legacy], log=lambda *_: None)
            assert P.audit(c, sep.model) == []
        eng.dispose()
        with pytest.raises(OperationalError):
            create_engine(legacy_url).connect()
    finally:
        _drop(sep, legacy)


def test_backup_as_the_backup_role_and_a_restore_drill(installed, tmp_path):
    """A settled sale (order event chain + receipt) written AS the runtime role, backed up AS the
    backup role, restored by the drill into a fresh database (same server: commerce's CI PostgreSQL is
    one cluster, hence allow_same_cluster) — row counts, privilege audit, production start-up and the
    event-chain / receipt integrity checks all pass on the copy."""
    from datetime import datetime, timezone

    from sqlalchemy.orm import sessionmaker

    from PE.commerce.models.listing import Listing
    from PE.commerce.models.seller import Seller, Shop
    from PE.commerce.services import proximity, settlement
    from PE.ops.backup import pg_restore_drill

    from PE.commerce.core import tenancy

    rt = create_engine(installed.url(installed.app))
    tag = uuid.uuid4().hex[:6]
    with sessionmaker(bind=rt)() as db:
        # OD-27 (2026-12-05): the runtime role writes only as a verified principal — the seller for its catalogue,
        # the buyer for the sale (core/tenancy.py) — as the API does.
        tenancy.bind(db, _principal(installed, f"seller-{tag}"))
        seller = Seller(user_uuid=f"seller-{tag}", display_name="Drill Seller")
        db.add(seller)
        db.flush()
        shop = Shop(seller_id=seller.id, name=f"Drill {tag}")
        proximity.set_location(shop, -1.2921, 36.8219)
        db.add(shop)
        db.flush()
        li = Listing(shop_id=shop.id, seller_id=seller.id, title="drill item", price_cents=5000, currency="KES",
                     stock_qty=3, created_at=datetime.now(timezone.utc))
        proximity.set_location(li, -1.2921, 36.8219)
        db.add(li)
        db.commit()
        tenancy.bind(db, _principal(installed, f"buyer-{tag}"))
        order = settlement.open_order(db, f"buyer-{tag}", li.id, offer_cents=None, idem_key=f"o-{tag}")
        settled = settlement.settle(db, f"buyer-{tag}", order.id, idem_key=f"s-{tag}")
        assert settled.status == "SETTLED"
    rt.dispose()

    pf = tmp_path / "pass"
    pf.write_text(uuid.uuid4().hex * 2)
    pf.chmod(0o600)
    dest = tmp_path / "backups"
    env = _env(installed, BACKUP_DATABASE_URL=installed.url(installed.model.backup), BACKUP_PASSPHRASE_FILE=str(pf))
    r = _py(["-m", "PE.ops.backup.pg_backup", "--service", "commerce", "--dest", str(dest)], env)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    status = json.loads((dest / "latest.json").read_text())
    manifest = json.loads((dest / status["manifest"]).read_text())
    assert manifest["row_counts"]["order_events"] >= 2 and manifest["row_counts"]["receipts"] >= 1

    prefix = installed.model.owner[: -len(P.COMMERCE.owner)]
    target = "cdrill_" + uuid.uuid4().hex[:8]
    app_env = {k: v for k, v in _env(installed).items() if k in (
        "PYTHONPATH", "COMMERCE_ENV", "COMMERCE_JWT_PUBLIC_KEY_INLINE", "WEESPAS_INTROSPECTION_SECRET",
        "SESSION_AUTHORITY_MODE", "REDIS_URL")}
    try:
        report = pg_restore_drill.drill(dest / status["manifest"], "commerce", target, _PG_URL, str(pf),
                                        prefix=prefix, allow_same_cluster=True, app_env=app_env)
        assert report["ok"] is True, json.dumps(report, indent=2)
        assert report["phases"]["app"]["integrity"] == {"order_event_chain_breaks": 0,
                                                        "receipts_not_bound_to_settle_ok": 0}
        # …and they were clean because they READ every row, not because row security hid them (2026-12-05: under
        # OD-27 the runtime role without a principal sees none, and this check had passed on an empty read)
        assert report["phases"]["app"]["examined"] == {"order_events": manifest["row_counts"]["order_events"],
                                                       "receipts": manifest["row_counts"]["receipts"]}
        print("COMMERCE DRILL " + json.dumps({"rto_seconds": report["rto_seconds"],
                                              "phases": {k: v["seconds"] for k, v in report["phases"].items()}}))
    finally:
        _admin(f"DROP DATABASE IF EXISTS {target} WITH (FORCE)")


def test_the_real_schema_has_row_security_no_large_objects_and_future_objects_reach_the_restore(tmp_path):
    """On the REAL commerce schema (installed by db_migrate): every commerce table has row-level security
    ENABLED and FORCED with its policies (OD-27 — CHANGED 2026-12-05: this test asserted the ABSENCE of row
    security until the Owner approved it; plan 15 §6 item 5 foresaw replacing that assertion), the backup role
    still dumps every row (BYPASSRLS), and there are no large objects; then a table and a sequence created AFTER install by the
    migration path (commerce_migrator → SET ROLE commerce_owner) are readable by commerce_backup with NO
    further GRANT, are in the backup it takes, and come back exactly from the restore drill."""
    from PE.ops.backup import pg_restore_drill

    sep = _provisioned()
    target = "cfut_" + uuid.uuid4().hex[:8]
    try:
        _provision(sep)
        r = _migrate(sep)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        eng = create_engine(sep.url())
        with eng.connect() as c:
            from PE.commerce.core import rls
            secured = {r[0] for r in c.execute(text("""SELECT c.relname FROM pg_class c JOIN pg_namespace n
                        ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'r'
                        AND c.relrowsecurity AND c.relforcerowsecurity"""))}
            assert secured == set(P.COMMERCE_ROW_SECURITY) == set(rls.TABLES)
            assert c.execute(text("SELECT count(*) FROM pg_policy")).scalar() > len(rls.TABLES)
            assert rls.findings(c) == []
            assert c.execute(text("SELECT count(*) FROM pg_largeobject_metadata")).scalar() == 0
        eng.dispose()
        mig = create_engine(sep.url(sep.model.migrator))
        with mig.begin() as c:
            c.exec_driver_sql(f"SET ROLE {sep.model.owner}")
            c.exec_driver_sql("CREATE TABLE future_ledger_note (id bigserial PRIMARY KEY, note text NOT NULL)")
            c.exec_driver_sql("INSERT INTO future_ledger_note (note) VALUES ('n-1'), ('n-2'), ('n-3')")
            c.exec_driver_sql("CREATE SEQUENCE future_counter")
            c.exec_driver_sql("SELECT setval('future_counter', 9001, true)")
        mig.dispose()
        bk = create_engine(sep.url(sep.model.backup))
        with bk.connect() as c:
            assert [r[0] for r in c.execute(text("SELECT note FROM future_ledger_note ORDER BY id"))] == ["n-1", "n-2", "n-3"]
            assert tuple(c.execute(text("SELECT last_value, is_called FROM future_counter")).one()) == (9001, True)
            assert P.backup_self_check(c) == []
        bk.dispose()

        pf = tmp_path / "pass"
        pf.write_text(uuid.uuid4().hex * 2)
        pf.chmod(0o600)
        dest = tmp_path / "backups"
        env = _env(sep, BACKUP_DATABASE_URL=sep.url(sep.model.backup), BACKUP_PASSPHRASE_FILE=str(pf))
        r = _py(["-m", "PE.ops.backup.pg_backup", "--service", "commerce", "--dest", str(dest)], env)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        status = json.loads((dest / "latest.json").read_text())
        manifest = json.loads((dest / status["manifest"]).read_text())
        assert manifest["row_counts"]["future_ledger_note"] == 3 and manifest["large_objects"] == {}
        assert manifest["sequences"]["future_counter"] == {"last_value": 9001, "is_called": True}
        prefix = sep.model.owner[: -len(P.COMMERCE.owner)]
        app_env = {k: v for k, v in _env(sep).items() if k in (
            "PYTHONPATH", "COMMERCE_ENV", "COMMERCE_JWT_PUBLIC_KEY_INLINE", "WEESPAS_INTROSPECTION_SECRET",
            "SESSION_AUTHORITY_MODE", "REDIS_URL")}
        report = pg_restore_drill.drill(dest / status["manifest"], "commerce", target, _PG_URL, str(pf),
                                        prefix=prefix, allow_same_cluster=True, app_env=app_env)
        assert report["ok"] is True, json.dumps(report, indent=2)
        restored = create_engine(make_url(_PG_URL).set(database=target).render_as_string(hide_password=False))
        with restored.connect() as c:
            assert [r[0] for r in c.execute(text("SELECT note FROM future_ledger_note ORDER BY id"))] == ["n-1", "n-2", "n-3"]
            assert tuple(c.execute(text("SELECT last_value, is_called FROM future_counter")).one()) == (9001, True)
        restored.dispose()
    finally:
        _admin(f"DROP DATABASE IF EXISTS {target} WITH (FORCE)")
        _drop(sep)
