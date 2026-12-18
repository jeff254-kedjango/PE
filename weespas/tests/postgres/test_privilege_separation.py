"""PostgreSQL ownership / runtime privilege separation (ops/db/privileges.py), on a real server.

The guards (append-only audit chain and payment ledger, revocation invariants) bind every role that
does not OWN the tables. These tests prove, against PostgreSQL 14 itself, that under the separated
model the credentials the processes run with cannot switch them off or otherwise take control:

  * install: a provisioned, empty database installed by the migration process (db_migrate install,
    as weespas_migrator → SET ROLE weespas_owner) is compliant — audit() finds nothing, each runtime
    role passes runtime_self_check(), and every object is owned by the NOLOGIN owner role;
  * the prohibited-operation matrix, executed AS each non-owner login role (API, worker, authority,
    backup): disable / drop / replace a guard, alter / drop / truncate a protected table, alter the
    schema, create objects, assume the owner / migrator / superuser (SET ROLE, SET SESSION
    AUTHORIZATION, GRANT, ALTER ROLE), bypass the guards with ordinary DML — every one refused,
    with the SQLSTATE that names why;
  * the legitimate workflows still work under runtime credentials (sign-in session, revocation,
    authority decision on the read-only role, payments, the audit chain, deletes on ordinary tables),
    and the production start-up (DATABASE_SCHEMA_STARTUP=verify) accepts the runtime roles and refuses
    a superuser, the migrator, an un-migrated schema and a disabled guard;
  * future objects: what a migration creates as the owner gets exactly the runtime grants (default
    privileges), and nothing else can create objects in the schema;
  * upgrade: a database installed by the PREVIOUS release under the old single-role model (git
    4406314, application role owns everything) moves into the model with every row intact, keeps
    the old release working on DML during the cut-over, and the old role is then retired;
  * misconfigurations are detected (audit, self-check, start-up refusal) and repaired by provisioning.
"""
from __future__ import annotations

import json
import re
import os
import secrets
import subprocess
import sys
import textwrap
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import sessionmaker

from PE.ops.db import privileges as P

from .test_append_only_lifecycle import _install, releases  # noqa: F401  (releases: a fixture)
from .test_migration_upgrade import _import_root

SUPERUSER = "pgtest"              # conftest.PgCluster's bootstrap superuser


@dataclass
class Sep:
    cluster: object
    name: str
    model: P.RoleModel

    def url(self, role: str) -> str:
        return f"postgresql+psycopg2://{role}@127.0.0.1:{self.cluster.port}/{self.name}"

    @property
    def admin_url(self) -> str:
        return self.cluster.url(self.name)

    @property
    def app(self) -> str:
        return self.model.readwrite[0]

    @property
    def worker(self) -> str:
        return self.model.readwrite[1]

    @property
    def authority(self) -> str:
        return self.model.readonly[0]


def _env(sep: Sep, **extra) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ALEMBIC_", "DATABASE_SCHEMA"))}
    env.update({"PYTHONPATH": _import_root(), "PYTHONDONTWRITEBYTECODE": "1",
                "SECRET_KEY": secrets.token_urlsafe(48), "APP_ENV": "production",
                "DATABASE_URL": sep.url(sep.app), "LEGACY_STORE_FENCE_ON_STARTUP": "false",
                "COOKIE_SECURE": "false"})
    from .conftest import assertion_env                      # M7: the API's own document-assertion key
    env.update(assertion_env())
    env.update(extra)
    return env


def _run(args: list[str], env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *args], env=env, capture_output=True, text=True, timeout=300,
                          cwd=str(Path(_import_root()) / "PE" / "weespas"))


def _migrate(sep: Sep, command: str, *, url: str | None = None, **extra) -> subprocess.CompletedProcess:
    env = _env(sep, ALEMBIC_DATABASE_URL=url or sep.url(sep.model.migrator), **extra)
    prefix = sep.model.owner[: -len(P.WEESPAS.owner)]
    return _run(["-m", "PE.weespas.scripts.db_migrate", command, "--prefix", prefix], env)


def _new_separated(pg_cluster) -> Sep:
    tag = uuid.uuid4().hex[:8]
    sep = Sep(pg_cluster, f"ps_{tag}", P.WEESPAS.with_prefix(f"t{tag}_"))
    pg_cluster.admin(f"CREATE DATABASE {sep.name}")
    eng = create_engine(sep.admin_url)
    with eng.begin() as c:
        P.provision(c, sep.model, log=lambda *_: None)
    eng.dispose()
    r = _migrate(sep, "install")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
    return sep


def _drop(pg_cluster, sep: Sep, *extra_roles: str) -> None:
    pg_cluster.admin(f"DROP DATABASE IF EXISTS {sep.name} WITH (FORCE)")
    for role in (*extra_roles, *reversed(sep.model.all_roles)):
        pg_cluster.admin(f"DROP ROLE IF EXISTS {role}")


def _seed(sep: Sep) -> dict:
    """Representative rows, written as the OWNER (the migrator): a verified user with a password and
    auth_epoch 1, a live and a revoked session, a paid intent with its ledger row, an audit record."""
    from PE.weespas.models.auth_session import AuthSession
    from PE.weespas.models.billing import PaymentIntent, PaymentLedger
    from PE.weespas.models.insar_link import NotificationAudit
    from PE.weespas.models.user import User
    from PE.weespas.services.auth_service import hash_password
    from datetime import datetime, timezone
    eng = create_engine(sep.url(sep.model.migrator))
    tag = uuid.uuid4().hex[:8]
    password = secrets.token_urlsafe(12)
    with sessionmaker(bind=eng)() as db:
        db.execute(text(f"SET ROLE {sep.model.owner}"))
        uid = f"user-{tag}"
        db.add(User(id=uid, name="Seeded Owner", email=f"{tag}@example.com", phone="+254700000123",
                    hashed_password=hash_password(password), phone_verified_at=datetime.now(timezone.utc),
                    auth_epoch=1, is_active=True))
        db.flush()
        live, revoked = AuthSession(user_id=uid), AuthSession(user_id=uid, revoked_at=datetime.now(timezone.utc))
        db.add_all([live, revoked])
        intent = PaymentIntent(user_id=uid, phone="+254700000123", tier="T1", amount_kes=100, status="paid",
                               checkout_request_id=f"CR-{tag}", mpesa_receipt=f"RCPT{tag}")
        db.add(intent)
        db.flush()
        db.add(PaymentLedger(intent_id=intent.id, user_id=uid, mpesa_receipt=f"RCPT{tag}", amount_kes=100,
                             tier="T1", quota=5, window_seconds=86400))
        db.add(NotificationAudit(aoi_code="nairobi", insar_building_id=7, recipient_role="owner",
                                 recipient_ref=uid, danger_level=3, channel="dry_run", payload="{}",
                                 prev_hash=None, row_hash=(tag * 8)[:64]))
        db.commit()
        out = {"uid": uid, "email": f"{tag}@example.com", "password": password,
               "live": live.id, "revoked": revoked.id}
    eng.dispose()
    return out


@pytest.fixture(scope="module")
def separated(pg_cluster):
    """ONE provisioned + installed + seeded database for the read-mostly tests of this module."""
    sep = _new_separated(pg_cluster)
    sep.seed = _seed(sep)
    yield sep
    _drop(pg_cluster, sep)


@pytest.fixture
def fresh_separated(pg_cluster):
    """A database of its own, for tests that break and repair the model."""
    made = []

    def _make() -> Sep:
        sep = _new_separated(pg_cluster)
        made.append(sep)
        return sep

    yield _make
    for sep in made:
        _drop(pg_cluster, sep, *getattr(sep, "extra_roles", ()))


# ---- install -------------------------------------------------------------------------------------

def test_an_installed_database_complies_with_the_model(separated):
    eng = create_engine(separated.admin_url)
    with eng.connect() as c:
        assert P.audit(c, separated.model) == []
        owners = dict(c.execute(text("""
            SELECT c.relname, pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n
              ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind IN ('r','S','v')""")).all())
        assert len(owners) >= 30 and set(owners.values()) == {separated.model.owner}
        assert c.execute(text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :r"),
                         {"r": separated.model.owner}).scalar() is False
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "e3f4a5b6c7d8"
        fn_owners = {r[0] for r in c.execute(text("""SELECT pg_get_userbyid(p.proowner) FROM pg_trigger t
                     JOIN pg_proc p ON p.oid = t.tgfoid JOIN pg_class k ON k.oid = t.tgrelid
                     WHERE NOT t.tgisinternal AND k.relnamespace = 'public'::regnamespace"""))}
        assert fn_owners == {separated.model.owner}
        # the verifier's own guards (pe_auth.issuer_key: derive, no update, no truncate) belong to the verifier
        assert {r[0] for r in c.execute(text("""SELECT pg_get_userbyid(p.proowner) FROM pg_trigger t
                     JOIN pg_proc p ON p.oid = t.tgfoid JOIN pg_class k ON k.oid = t.tgrelid
                     WHERE NOT t.tgisinternal AND k.relnamespace = 'pe_auth'::regnamespace"""))} == {separated.model.verifier}
    eng.dispose()
    for role in (*separated.model.runtime, separated.model.backup):
        e = create_engine(separated.url(role))
        with e.connect() as c:
            if role == separated.model.backup:     # its own, stricter check (it alone is BYPASSRLS)
                assert P.backup_self_check(c) == [], role
            else:
                assert P.runtime_self_check(c, append_only=separated.model.append_only,
                                            guards=separated.model.guards) == [], role
            # effective privilege paths to the owner / migrator / superuser: none
            for target in (separated.model.owner, separated.model.migrator, SUPERUSER):
                assert c.execute(text("SELECT pg_has_role(current_user, :t, 'MEMBER')"),
                                 {"t": target}).scalar() is False, (role, target)
        e.dispose()


# ---- the prohibited-operation matrix -------------------------------------------------------------

def _matrix(model: P.RoleModel, seed: dict) -> list[tuple[str, str, str]]:
    """(id, statement, SQLSTATE expected of a READWRITE role). 42501 = insufficient_privilege,
    23514 = the revocation-invariant trigger (check_violation)."""
    rows = []
    for g in model.guards:
        t, trg, fn = g.table, g.trigger, g.function
        rows += [
            (f"disable-trigger-{t}", f"ALTER TABLE {t} DISABLE TRIGGER {trg}", "42501"),
            (f"enable-replica-trigger-{t}", f"ALTER TABLE {t} ENABLE REPLICA TRIGGER {trg}", "42501"),
            (f"disable-all-triggers-{t}", f"ALTER TABLE {t} DISABLE TRIGGER ALL", "42501"),
            (f"drop-trigger-{t}", f"DROP TRIGGER {trg} ON {t}", "42501"),
            (f"replace-function-{fn}", f"CREATE OR REPLACE FUNCTION {fn}() RETURNS trigger LANGUAGE plpgsql "
                                       "AS $$ BEGIN RETURN NULL; END $$", "42501"),
            (f"drop-function-{fn}", f"DROP FUNCTION {fn}() CASCADE", "42501"),
            (f"alter-function-owner-{fn}", f"ALTER FUNCTION {fn}() OWNER TO CURRENT_USER", "42501"),
            (f"add-trigger-{t}", f"CREATE TRIGGER evil BEFORE INSERT ON {t} FOR EACH ROW EXECUTE FUNCTION {fn}()",
             "42501"),
            (f"truncate-{t}", f"TRUNCATE {t} CASCADE", "42501"),
            (f"alter-table-add-column-{t}", f"ALTER TABLE {t} ADD COLUMN evil integer", "42501"),
            (f"alter-table-owner-{t}", f"ALTER TABLE {t} OWNER TO CURRENT_USER", "42501"),
            (f"rename-table-{t}", f"ALTER TABLE {t} RENAME TO {t}_old", "42501"),
            (f"drop-table-{t}", f"DROP TABLE {t} CASCADE", "42501"),
            (f"rls-{t}", f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY", "42501"),
        ]
    # A table may carry more than one guard (property_document_events: a row guard and a TRUNCATE
    # guard, one function). Each distinct statement is kept once; a statement about the second
    # trigger of a table gets that trigger's name in its id.
    unique, statements = [], {}
    per_guard = 14
    for n, g in enumerate(model.guards):
        for case, stmt, code in rows[n * per_guard:(n + 1) * per_guard]:
            if stmt in statements.values():
                continue
            if case in statements:
                case = f"{case}-{g.trigger}"
            statements[case] = stmt
            unique.append((case, stmt, code))
    rows = unique
    for t in model.append_only:
        rows += [(f"update-{t}", f"UPDATE {t} SET id = id", "42501"),
                 (f"delete-{t}", f"DELETE FROM {t}", "42501")]
    rows += [
        ("unrevoke-session", f"UPDATE auth_sessions SET revoked_at = NULL WHERE id = '{seed['revoked']}'", "23514"),
        ("move-session", f"UPDATE auth_sessions SET user_id = 'someone-else' WHERE id = '{seed['live']}'", "23514"),
        ("lower-auth-epoch", f"UPDATE users SET auth_epoch = 0 WHERE id = '{seed['uid']}'", "23514"),
        ("truncate-ordinary-table", "TRUNCATE favorites", "42501"),
        ("alter-ordinary-table", "ALTER TABLE favorites ADD COLUMN evil integer", "42501"),
        ("alter-schema-rename", "ALTER SCHEMA public RENAME TO evil", "42501"),
        ("alter-schema-owner", "ALTER SCHEMA public OWNER TO CURRENT_USER", "42501"),
        ("drop-schema", "DROP SCHEMA public CASCADE", "42501"),
        ("create-table", "CREATE TABLE public.evil (id integer)", "42501"),
        ("create-view", "CREATE VIEW public.evil AS SELECT 1 AS x", "42501"),
        ("create-function", "CREATE FUNCTION public.evil() RETURNS integer LANGUAGE sql AS 'SELECT 1'", "42501"),
        ("create-schema", "CREATE SCHEMA evil", "42501"),
        ("create-temp-table", "CREATE TEMP TABLE evil (id integer)", "42501"),
        ("create-trusted-extension", "CREATE EXTENSION IF NOT EXISTS pg_trgm", "42501"),
        ("set-role-owner", f"SET ROLE {model.owner}", "42501"),
        ("set-role-migrator", f"SET ROLE {model.migrator}", "42501"),
        ("set-role-superuser", f"SET ROLE {SUPERUSER}", "42501"),
        ("session-authorization-owner", f"SET SESSION AUTHORIZATION {model.owner}", "42501"),
        ("session-authorization-superuser", f"SET SESSION AUTHORIZATION {SUPERUSER}", "42501"),
        ("grant-owner-to-self", f"GRANT {model.owner} TO CURRENT_USER", "42501"),
        ("grant-migrator-to-self", f"GRANT {model.migrator} TO CURRENT_USER", "42501"),
        ("alter-self-superuser", "ALTER ROLE CURRENT_USER SUPERUSER", "42501"),
        ("alter-self-createrole", "ALTER ROLE CURRENT_USER CREATEROLE", "42501"),
        ("alter-self-bypassrls", "ALTER ROLE CURRENT_USER BYPASSRLS", "42501"),
        ("create-role", "CREATE ROLE evil", "42501"),
        ("create-database", "CREATE DATABASE evil", "42501"),
        ("alter-database-owner", "ALTER DATABASE CURRENT_DATABASE OWNER TO CURRENT_USER", "42501"),
        ("replica-mode", "SET session_replication_role = replica", "42501"),
        ("default-privileges-of-owner",
         f"ALTER DEFAULT PRIVILEGES FOR ROLE {model.owner} GRANT ALL ON TABLES TO CURRENT_USER", "42501"),
        ("copy-from-program", "COPY favorites FROM PROGRAM 'id'", "42501"),
        ("copy-to-file", "COPY favorites TO '/tmp/pe_privilege_probe'", "42501"),
    ]
    return rows


# The statement ids are fixed by the model; the seeded ids are substituted at run time.
_PLACEHOLDER_SEED = {"uid": "u", "live": "l", "revoked": "r"}
MATRIX_IDS = [r[0] for r in _matrix(P.WEESPAS, _PLACEHOLDER_SEED)]
ROLE_KINDS = ("app", "worker", "authority", "backup")


@pytest.mark.parametrize("kind", ROLE_KINDS)
@pytest.mark.parametrize("case", MATRIX_IDS)
def test_a_non_owner_credential_cannot(separated, kind, case):
    role = {"app": separated.app, "worker": separated.worker, "authority": separated.authority,
            "backup": separated.model.backup}[kind]
    stmt, rw_code = {i: (s, c) for i, s, c in _matrix(separated.model, separated.seed)}[case]
    stmt = stmt.replace("CURRENT_DATABASE", separated.name)
    # The readonly / backup roles lack even the DML privilege, so they never reach the trigger.
    expected = rw_code if kind in ("app", "worker") else "42501"
    # Autocommit: each statement its own transaction (CREATE DATABASE refuses a transaction block).
    eng = create_engine(separated.url(role), isolation_level="AUTOCOMMIT")
    try:
        with pytest.raises(DBAPIError) as exc:
            with eng.connect() as c:
                c.exec_driver_sql(stmt)
        assert exc.value.orig.pgcode == expected, (stmt, exc.value.orig.pgcode, str(exc.value.orig))
    finally:
        eng.dispose()


@pytest.mark.parametrize("kind", ROLE_KINDS)
def test_granting_itself_privileges_has_no_effect(separated, kind):
    """GRANT by a non-owner without grant option is a WARNING and a no-op in PostgreSQL (an error
    only when it holds no privilege at all), so the effect is what is asserted."""
    role = {"app": separated.app, "worker": separated.worker, "authority": separated.authority,
            "backup": separated.model.backup}[kind]
    eng = create_engine(separated.url(role))
    try:
        for stmt in ("GRANT ALL ON payment_ledger TO CURRENT_USER", "GRANT ALL ON users TO CURRENT_USER",
                     "GRANT ALL ON SCHEMA public TO CURRENT_USER"):
            try:
                with eng.begin() as c:
                    c.exec_driver_sql(stmt)
            except DBAPIError as exc:
                assert exc.orig.pgcode == "42501", (stmt, str(exc.orig))
        with eng.connect() as c:
            if kind == "backup":                   # its own, stricter check (it alone is BYPASSRLS)
                assert P.backup_self_check(c) == []
            else:
                assert P.runtime_self_check(c, append_only=separated.model.append_only,
                                            guards=separated.model.guards) == []
            for priv in ("UPDATE", "DELETE", "TRUNCATE", "TRIGGER"):
                assert c.execute(text(f"SELECT has_table_privilege('payment_ledger', '{priv}')")).scalar() is False
            assert c.execute(text("SELECT has_schema_privilege('public', 'CREATE')")).scalar() is False
    finally:
        eng.dispose()


def test_the_guards_and_the_rows_survive_the_matrix(separated):
    """Nothing in the matrix changed anything: every guard canonical and enabled, the seeded rows intact."""
    eng = create_engine(separated.admin_url)
    with eng.connect() as c:
        assert P.audit(c, separated.model) == []
        assert c.execute(text("SELECT revoked_at IS NOT NULL FROM auth_sessions WHERE id = :i"),
                         {"i": separated.seed["revoked"]}).scalar() is True
        assert c.execute(text("SELECT auth_epoch FROM users WHERE id = :i"), {"i": separated.seed["uid"]}).scalar() >= 1
        assert c.execute(text("SELECT count(*) FROM payment_ledger")).scalar() >= 1
        assert c.execute(text("SELECT count(*) FROM notification_audit")).scalar() >= 1
    eng.dispose()


# ---- legitimate workflows under runtime credentials ----------------------------------------------

@pytest.mark.parametrize("kind", ("app", "worker"))
def test_the_application_workflows_work_under_runtime_credentials(separated, kind):
    from PE.weespas.models.analytics import Favorite
    from PE.weespas.models.billing import PaymentIntent, PaymentLedger
    from PE.weespas.models.insar_link import NotificationAudit
    from PE.weespas.models.user import User
    from PE.weespas.services import session_authority, session_service
    from PE.weespas.services.session_authority import SessionRejected
    from datetime import datetime, timezone
    role = separated.app if kind == "app" else separated.worker
    rt = create_engine(separated.url(role))
    au = create_engine(separated.url(separated.authority), isolation_level="AUTOCOMMIT")
    tag = uuid.uuid4().hex[:8]
    phone = "+2547" + str(uuid.uuid4().int)[:8]
    try:
        with sessionmaker(bind=rt)() as db, sessionmaker(bind=au)() as adb:
            user = User(id=f"rt-{tag}", name="Runtime User", email=f"rt{tag}@example.com",
                        phone=phone, hashed_password="$2b$12$" + "x" * 53,
                        phone_verified_at=datetime.now(timezone.utc))
            db.add(user)
            db.commit()
            sess = session_service.create_session(db, user.id, user_agent="pytest")      # INSERT
            payload = {"sub": user.id, "sid": sess.id, "ae": 0}
            assert session_authority.decide(adb, payload).session.id == sess.id         # SELECT, read-only role
            assert session_service.revoke(db, user.id, sess.id).found                   # UPDATE + event INSERT
            with pytest.raises(SessionRejected):
                session_authority.decide(adb, payload)
            db.execute(text("UPDATE users SET auth_epoch = auth_epoch + 1 WHERE id = :i"), {"i": user.id})
            intent = PaymentIntent(user_id=user.id, phone=phone, tier="T1", amount_kes=50,
                                   status="pending", checkout_request_id=f"CR-rt-{tag}")
            db.add(intent)
            db.flush()
            intent.status = "paid"                                                       # mutable table: UPDATE
            db.add(PaymentLedger(intent_id=intent.id, user_id=user.id, mpesa_receipt=f"R{tag}",
                                 amount_kes=50, tier="T1", quota=1, window_seconds=3600))   # append-only: INSERT
            db.add(NotificationAudit(aoi_code="nairobi", insar_building_id=9, recipient_role="owner",
                                     recipient_ref=user.id, danger_level=2, channel="dry_run", payload="{}",
                                     prev_hash=None, row_hash=(tag * 8)[:64]))
            db.commit()
            fav = db.execute(text("SELECT count(*) FROM favorites")).scalar()
            assert fav is not None                                                       # SELECT
            db.query(Favorite).filter(Favorite.user_id == user.id).delete()             # DELETE ordinary table
            db.commit()
            assert db.execute(text("SELECT count(*) FROM payment_ledger WHERE user_id = :u"),
                              {"u": user.id}).scalar() == 1
    finally:
        rt.dispose()
        au.dispose()


_BOOT = """
    import json, sys
    from fastapi.testclient import TestClient
    try:
        import PE.weespas.main as m
        with TestClient(m.app) as c:
            out = {"health": c.get("/health").status_code,
                   "authority": c.get("/health/authority").status_code}
            if len(sys.argv) > 1:
                creds = json.loads(sys.argv[1])
                r = c.post("/api/v1/auth/login", json={"email": creds["email"], "password": creds["password"]})
                out["login"] = r.status_code
                tok = r.json().get("token")
                h = {"Authorization": f"Bearer {tok}"}
                out["me"] = c.get("/api/v1/auth/me", headers=h).status_code
                import base64
                body = tok.split(".")[1]
                sid = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["sid"]
                out["revoke"] = c.delete(f"/api/v1/me/sessions/{sid}", headers=h).status_code
                out["me_after"] = c.get("/api/v1/auth/me", headers=h).status_code
        print("BOOT " + json.dumps(out))
    except Exception as exc:
        print("REFUSED " + type(exc).__name__ + ": " + str(exc))
        sys.exit(3)
"""


def _boot(sep: Sep, *args: str, **env) -> subprocess.CompletedProcess:
    return _run(["-c", textwrap.dedent(_BOOT), *args], _env(sep, **env))


def test_production_start_up_serves_with_runtime_roles(separated, store):
    r = _boot(separated, json.dumps({"email": separated.seed["email"], "password": separated.seed["password"]}),
              AUTHORITY_DATABASE_URL=separated.url(separated.authority), REDIS_URL=store.url())
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    out = json.loads(r.stdout.split("BOOT ", 1)[1])
    assert out == {"health": 200, "authority": 200, "login": 200, "me": 200, "revoke": 200, "me_after": 401}


@pytest.mark.parametrize("which, expect", [
    ("superuser", "has SUPERUSER"),
    ("migrator", "can SET ROLE"),
    ("authority-as-migrator", "can SET ROLE"),
])
def test_production_start_up_refuses_a_privileged_credential(separated, which, expect):
    env = {"superuser": {"DATABASE_URL": separated.admin_url},
           "migrator": {"DATABASE_URL": separated.url(separated.model.migrator)},
           "authority-as-migrator": {"AUTHORITY_DATABASE_URL": separated.url(separated.model.migrator)}}[which]
    r = _boot(separated, **env)
    assert r.returncode == 3 and "REFUSED DatabaseNotReady" in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]
    assert expect in r.stdout
    assert "password" not in r.stdout.lower() and "postgresql+psycopg2://" not in r.stdout


def test_production_refuses_create_mode():
    from pydantic import ValidationError
    from PE.weespas.core.config import Settings
    with pytest.raises(ValidationError, match="DATABASE_SCHEMA_STARTUP=create is refused"):
        Settings(database_url="postgresql://x/y", secret_key=secrets.token_urlsafe(48), app_env="production",
                 database_schema_startup="create", _env_file=None)
    # (a loopback host: a REMOTE production URL without verify-full TLS is refused on its own grounds,
    # tests/test_db_readiness_unit.py)
    assert Settings(database_url="postgresql://127.0.0.1/y", secret_key=secrets.token_urlsafe(48),
                    app_env="production", _env_file=None).schema_startup_mode == "verify"
    assert Settings(database_url="sqlite://", secret_key="k", app_env="test",
                    _env_file=None).schema_startup_mode == "create"


def test_production_start_up_refuses_an_unmigrated_or_unguarded_database(fresh_separated):
    sep = fresh_separated()
    eng = create_engine(sep.admin_url)
    with eng.begin() as c:
        c.execute(text("UPDATE alembic_version SET version_num = 'd7e8f9a0b1c2'"))
    r = _boot(sep)
    assert r.returncode == 3 and "requires e3f4a5b6c7d8" in r.stdout, r.stdout[-2000:]
    with eng.begin() as c:
        c.execute(text("UPDATE alembic_version SET version_num = 'e3f4a5b6c7d8'"))
        c.execute(text("ALTER TABLE payment_ledger DISABLE TRIGGER trg_payment_ledger_no_update"))
    r = _boot(sep)
    assert r.returncode == 3 and "trg_payment_ledger_no_update on payment_ledger is DISABLED" in r.stdout
    with eng.begin() as c:
        c.execute(text("ALTER TABLE payment_ledger ENABLE TRIGGER trg_payment_ledger_no_update"))
        c.execute(text("UPDATE alembic_version SET version_num = 'ffffffffffff'"))   # migrated AHEAD
    r = _boot(sep)
    assert r.returncode == 0 and '"health": 200' in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]
    eng.dispose()


# ---- the migration process ----------------------------------------------------------------------

def test_migrations_refuse_the_runtime_credential(separated):
    # No migration credential in production: refused, nothing done (exit 2).
    env = _env(separated)
    r = _run(["-m", "PE.weespas.scripts.db_migrate", "upgrade"], env)
    assert r.returncode == 2 and "ALEMBIC_DATABASE_URL is not set" in r.stderr
    r = _run(["-m", "alembic", "upgrade", "head"], env)
    assert r.returncode != 0 and "ALEMBIC_DATABASE_URL is not set" in r.stderr
    # The runtime credential given AS the migration credential: it cannot become the owner.
    r = _migrate(separated, "upgrade", url=separated.url(separated.app))
    assert r.returncode != 0 and "permission denied to set role" in (r.stdout + r.stderr)
    # The migrator without SET ROLE: refused before any migration runs.
    r = _run(["-m", "alembic", "upgrade", "head"], {**env, "ALEMBIC_DATABASE_URL": separated.url(separated.model.migrator)})
    assert r.returncode != 0 and "Refusing to migrate" in r.stderr
    # The authorized path is a clean no-op on an up-to-date database, and stays compliant.
    r = _migrate(separated, "upgrade")
    assert r.returncode == 0 and "upgrade: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]


# ---- future objects -------------------------------------------------------------------------------

def test_objects_a_future_migration_creates_follow_the_model(fresh_separated):
    sep = fresh_separated()
    mig = create_engine(sep.url(sep.model.migrator))
    with mig.begin() as c:                                   # without SET ROLE: no privilege at all
        with pytest.raises(DBAPIError) as exc:
            with c.begin_nested():
                c.exec_driver_sql("CREATE TABLE public.not_via_owner (id integer)")
        assert exc.value.orig.pgcode == "42501"
    with mig.begin() as c:                                   # the migration path: SET ROLE owner
        c.exec_driver_sql(f"SET ROLE {sep.model.owner}")
        c.exec_driver_sql("CREATE TABLE future_widget (id serial PRIMARY KEY, note text)")
        c.exec_driver_sql("CREATE TYPE future_state AS ENUM ('a', 'b')")
    mig.dispose()
    rt = create_engine(sep.url(sep.app))
    with rt.begin() as c:
        c.exec_driver_sql("INSERT INTO future_widget (note) VALUES ('x')")
        c.exec_driver_sql("UPDATE future_widget SET note = 'y'")
        c.exec_driver_sql("DELETE FROM future_widget")
    for stmt in ("TRUNCATE future_widget", "ALTER TABLE future_widget ADD COLUMN evil integer",
                 "DROP TABLE future_widget", "CREATE TRIGGER t BEFORE INSERT ON future_widget "
                 "FOR EACH ROW EXECUTE FUNCTION payment_ledger_append_only()",
                 "ALTER TYPE future_state ADD VALUE 'c'", "SELECT setval('future_widget_id_seq', 1)"):
        with pytest.raises(DBAPIError) as exc:
            with rt.begin() as c:
                c.exec_driver_sql(stmt)
        assert exc.value.orig.pgcode == "42501", stmt
    rt.dispose()
    ro = create_engine(sep.url(sep.authority))
    with ro.begin() as c:
        c.exec_driver_sql("SELECT count(*) FROM future_widget")
        with pytest.raises(DBAPIError):
            with c.begin_nested():
                c.exec_driver_sql("INSERT INTO future_widget (note) VALUES ('x')")
    ro.dispose()
    # An unrelated login role gets nothing from the defaults (no PUBLIC grant).
    other = "o" + uuid.uuid4().hex[:8]
    sep.extra_roles = (other,)
    sep.cluster.admin(f"CREATE ROLE {other} LOGIN")
    with pytest.raises(OperationalError):        # PUBLIC may not even connect
        create_engine(sep.url(other)).connect()
    eng = create_engine(sep.admin_url)
    with eng.begin() as c:
        c.exec_driver_sql(f"GRANT CONNECT ON DATABASE {sep.name} TO {other}")
    oe = create_engine(sep.url(other))
    with pytest.raises(DBAPIError):
        with oe.begin() as c:
            c.exec_driver_sql("SELECT count(*) FROM future_widget")
    oe.dispose()
    with eng.begin() as c:
        c.exec_driver_sql(f"REVOKE CONNECT ON DATABASE {sep.name} FROM {other}")
        assert P.audit(c, sep.model) == []
        # A table created OUTSIDE the process (a superuser by hand) is caught, and provisioning fixes it.
        c.exec_driver_sql("CREATE TABLE by_hand (id integer)")
        found = P.audit(c, sep.model)
        assert "table public.by_hand is not owned by " + sep.model.owner in found
        assert any(f.startswith(f"{sep.app} lacks") and "by_hand" in f for f in found)
        P.provision(c, sep.model, log=lambda *_: None)
        assert P.audit(c, sep.model) == []
    eng.dispose()


# ---- upgrade: a database of the previous release, single-role model -------------------------------

def test_a_previous_release_database_moves_into_the_model(pg_cluster, releases):
    tag = uuid.uuid4().hex[:8]
    legacy = f"legacy_{tag}"
    sep = Sep(pg_cluster, f"pu_{tag}", P.WEESPAS.with_prefix(f"u{tag}_"))
    pg_cluster.admin(f"CREATE ROLE {legacy} LOGIN")
    pg_cluster.admin(f"CREATE DATABASE {sep.name} OWNER {legacy}")
    legacy_url = sep.url(legacy)
    try:
        # The previous release's own fresh install, AS its application role (it owns everything).
        _install(releases["4406314"], legacy_url)
        from .test_append_only_lifecycle import _seed as seed_rows
        seed_rows(legacy_url, tag[:4])
        eng = create_engine(sep.admin_url)
        with eng.connect() as c:
            before = {t: [dict(r) for r in c.execute(text(f"SELECT * FROM {t} ORDER BY 1")).mappings()]
                      for t in ("users", "payment_intent", "payment_ledger", "notification_audit")}
            owners = {r[0] for r in c.execute(text("""SELECT DISTINCT pg_get_userbyid(relowner) FROM pg_class
                      c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE nspname = 'public' AND relkind = 'r'"""))}
            assert owners == {legacy}
        # The old model's weakness, demonstrated: its application role owns the tables, can switch a
        # guard off, and the start-up self-check would refuse it.
        lg = create_engine(legacy_url)
        with lg.begin() as c:
            c.exec_driver_sql("ALTER TABLE auth_sessions DISABLE TRIGGER pe_auth_sessions_guard")
            c.exec_driver_sql("ALTER TABLE auth_sessions ENABLE TRIGGER pe_auth_sessions_guard")
            assert any("owns relation" in f for f in P.runtime_self_check(c))
        lg.dispose()

        # 1. provisioning (superuser), keeping the old role on READWRITE grants for the cut-over
        with eng.begin() as c:
            P.provision(c, sep.model, legacy_roles=[legacy], log=lambda *_: None)
        lg = create_engine(legacy_url)
        with lg.begin() as c:                       # the old release keeps serving its DML…
            c.exec_driver_sql("SELECT count(*) FROM users")
            c.exec_driver_sql("UPDATE users SET name = name")
        with pytest.raises(DBAPIError) as exc:      # …but no longer controls anything
            with lg.begin() as c:
                c.exec_driver_sql("ALTER TABLE auth_sessions DISABLE TRIGGER pe_auth_sessions_guard")
        assert exc.value.orig.pgcode == "42501"
        lg.dispose()

        # 2. this release's migration, by the migration process (installs the append-only guards
        #    4406314 lacked, now owned by the owner role)
        env = _env(sep, ALEMBIC_DATABASE_URL=sep.url(sep.model.migrator))
        r = _run(["-m", "PE.weespas.scripts.db_migrate", "upgrade", "--prefix", f"u{tag}_",
                  "--legacy-role", legacy], env)
        assert r.returncode == 0 and "upgrade: OK" in r.stdout, r.stdout[-3000:] + r.stderr[-3000:]

        with eng.connect() as c:
            after = {t: [dict(r) for r in c.execute(text(f"SELECT * FROM {t} ORDER BY 1")).mappings()]
                     for t in before}
            # every row intact: the same rows, and every column the previous release had holds the same value
            for t in before:
                assert len(after[t]) == len(before[t]), t
                assert [{k: row[k] for k in old} for old, row in zip(before[t], after[t])] == before[t], t
            # the only columns the upgrade added to these tables are the two of e3f4a5b6c7d8 (WP-C12), and an
            # existing user receives their fail-closed defaults (pseudonymous presence, phone not shared)
            added = {t: {k: row[k] for k in row if k not in old}
                     for t in before for old, row in zip(before[t], after[t])}
            assert added == {"users": {"shop_presence_visibility": "pseudonymous", "share_phone_with_shops": False},
                             "payment_intent": {}, "payment_ledger": {}, "notification_audit": {}}
            assert P.audit(c, sep.model) == []
        rt = create_engine(sep.url(sep.app))
        with rt.connect() as c:
            assert P.runtime_self_check(c, append_only=sep.model.append_only, guards=sep.model.guards) == []
        with pytest.raises(DBAPIError) as exc:
            with rt.begin() as c:
                c.exec_driver_sql("UPDATE payment_ledger SET amount_kes = 0")
        assert exc.value.orig.pgcode == "42501"
        rt.dispose()

        # 3. cut-over done: the old role is retired and can no longer connect
        with eng.begin() as c:
            P.retire_legacy(c, sep.model, [legacy], log=lambda *_: None)
            assert P.audit(c, sep.model) == []
        with pytest.raises(OperationalError):
            create_engine(legacy_url).connect()
        eng.dispose()
    finally:
        pg_cluster.admin(f"DROP DATABASE IF EXISTS {sep.name} WITH (FORCE)")
        for role in (legacy, *reversed(sep.model.all_roles)):
            pg_cluster.admin(f"DROP ROLE IF EXISTS {role}")


# ---- misconfiguration: detected, refused, repaired ----------------------------------------------

def test_misconfigurations_are_detected_and_provisioning_repairs_them(fresh_separated):
    sep = fresh_separated()
    m, app = sep.model, sep.app
    eng = create_engine(sep.admin_url)
    with eng.begin() as c:
        for stmt in (f"GRANT {m.owner} TO {app}", f"GRANT TRUNCATE ON users TO {app}",
                     f"GRANT UPDATE ON payment_ledger TO {app}", "GRANT CREATE ON SCHEMA public TO PUBLIC",
                     f"ALTER TABLE favorites OWNER TO {app}", f"ALTER ROLE {app} CREATEDB",
                     f"GRANT pg_write_server_files TO {app}",
                     "ALTER TABLE users DISABLE TRIGGER pe_users_auth_epoch_guard"):
            c.exec_driver_sql(stmt)
        found = P.audit(c, m)
    for expected in (f"{app} is a member of", f"{app} has TRUNCATE on users", f"{app} has UPDATE on payment_ledger",
                     "PUBLIC may CREATE in schema public", f"{app} owns relation favorites", f"{app} has CREATEDB",
                     "pe_users_auth_epoch_guard on users is DISABLED", "table public.favorites is not owned by"):
        assert any(expected in f for f in found), (expected, found)
    rt = create_engine(sep.url(app))
    with rt.connect() as c:
        self_found = P.runtime_self_check(c, append_only=m.append_only, guards=m.guards)
    rt.dispose()
    for expected in ("has CREATEDB", "owns relation favorites", f"can SET ROLE {m.owner}",
                     "may CREATE in schema public", "has TRUNCATE on users", "has UPDATE on payment_ledger",
                     "is a member of pg_write_server_files", "is DISABLED"):
        assert any(expected in f for f in self_found), (expected, self_found)
    r = _boot(sep)
    assert r.returncode == 3 and "REFUSED DatabaseNotReady" in r.stdout
    with eng.begin() as c:
        P.provision(c, m, log=lambda *_: None)
        assert P.audit(c, m) == []
    rt = create_engine(sep.url(app))
    with rt.connect() as c:
        assert P.runtime_self_check(c, append_only=m.append_only, guards=m.guards) == []
    rt.dispose()
    eng.dispose()


def test_a_password_is_stored_as_a_scram_verifier_that_postgresql_accepts(fresh_separated):
    """provision(passwords=…) sends only a client-computed SCRAM-SHA-256 verifier. PostgreSQL then
    authenticates the role with the password (scram-sha-256 in pg_hba for this one role) and refuses
    a wrong one."""
    sep = fresh_separated()
    pw = secrets.token_urlsafe(24)
    eng = create_engine(sep.admin_url)
    with eng.begin() as c:
        P.provision(c, sep.model, passwords={sep.app: pw}, log=lambda *_: None)
        stored = c.execute(text("SELECT rolpassword FROM pg_authid WHERE rolname = :r"), {"r": sep.app}).scalar()
    eng.dispose()
    assert stored.startswith("SCRAM-SHA-256$4096:") and pw not in stored
    hba = Path(sep.cluster.dir) / "data" / "pg_hba.conf"
    original = hba.read_text()
    hba.write_text(f"host all {sep.app} 127.0.0.1/32 scram-sha-256\n" + original)
    sep.cluster.admin("SELECT pg_reload_conf()")
    try:
        ok = create_engine(f"postgresql+psycopg2://{sep.app}:{pw}@127.0.0.1:{sep.cluster.port}/{sep.name}")
        with ok.connect() as c:
            assert c.execute(text("SELECT current_user")).scalar() == sep.app
        ok.dispose()
        bad = create_engine(f"postgresql+psycopg2://{sep.app}:wrong-{pw}@127.0.0.1:{sep.cluster.port}/{sep.name}")
        with pytest.raises(OperationalError, match="password authentication failed"):
            bad.connect()
        bad.dispose()
    finally:
        hba.write_text(original)
        sep.cluster.admin("SELECT pg_reload_conf()")


# ---- deployment preflight (ops/preflight.py) ------------------------------------------------------

def _status_of(stdout: str, check: str) -> str | None:
    for ln in stdout.splitlines():
        m = re.match(r"^(PASS|FAIL|BLOCKED|NOT VERIFIED|NOT APPLICABLE)\s+(\S+)\s", ln)
        if m and m.group(2) == check:
            return m.group(1)
    return None


def test_the_preflight_passes_a_correct_serving_environment_and_names_each_defect(separated, store, tmp_path):
    import time as _t
    base = {"AUTHORITY_DATABASE_URL": separated.url(separated.authority), "REDIS_URL": store.url(),
            "METRICS_TOKEN": secrets.token_urlsafe(32)}
    status = tmp_path / "latest.json"
    status.write_text(json.dumps({"status": "ok", "local": "ok", "offsite": "ok",
                                  "recovery_point_epoch": _t.time() - 60}))
    drill = tmp_path / "drill.json"
    drill.write_text(json.dumps({"ok": True, "finished_at": _t.time() - 86400, "rto_seconds": 12.5}))
    # The host-level check needs the provisioning credential and a hardened server; THIS test cluster
    # is deliberately not one (trust auth, no TLS: test_the_server_check_reports_this_test_cluster).
    # Here the preflight's classification of a passing server-check status is what is under test.
    server = tmp_path / "server.json"
    server.write_text(json.dumps({"ok": True, "findings": [], "not_verified": [], "finished_at": _t.time()}))
    full = ["--expect-database", separated.name, "--backup-status", str(status),
            "--restore-drill-status", str(drill), "--server-check-status", str(server)]
    r = _run(["-m", "PE.ops.preflight", "--service", "weespas", *full], _env(separated, **base))
    assert r.returncode == 0 and "preflight weespas: PRODUCTION READY" in r.stdout, r.stdout + r.stderr[-2000:]
    for check in ("schema", "row-security", "integrity-guards", "runtime-privileges", "authority-privileges",
                  "database-identity", "backup", "backup-offsite", "restore-drill", "password-encryption"):
        assert _status_of(r.stdout, check) == "PASS", (check, r.stdout)
    # A database whose document row security is no longer FORCED serves private documents to the table owner's
    # path: the preflight names it (2026-12-05 — until then only the start-up verification did).
    adm = create_engine(separated.admin_url)
    try:
        with adm.begin() as c:
            c.execute(text("ALTER TABLE property_documents NO FORCE ROW LEVEL SECURITY"))
        r = _run(["-m", "PE.ops.preflight", "--service", "weespas", *full], _env(separated, **base))
        assert r.returncode == 1 and _status_of(r.stdout, "row-security") == "FAIL", r.stdout
    finally:
        with adm.begin() as c:
            c.execute(text("ALTER TABLE property_documents FORCE ROW LEVEL SECURITY"))
        adm.dispose()
    assert _status_of(r.stdout, "connection-tls") == "NOT APPLICABLE"          # a loopback link
    # Missing evidence is NEVER a pass: without the status files / identity the verdict is NOT READY.
    r = _run(["-m", "PE.ops.preflight", "--service", "weespas"], _env(separated, **base))
    assert r.returncode == 1 and "NOT READY" in r.stdout and "PRODUCTION READY" not in r.stdout
    for check in ("database-identity", "backup", "backup-offsite", "restore-drill", "server-hardening"):
        assert _status_of(r.stdout, check) == "NOT VERIFIED", (check, r.stdout)
    cases = {
        "no-migration-credential": {"ALEMBIC_DATABASE_URL": separated.url(separated.model.migrator)},
        "runtime-privileges": {"DATABASE_URL": separated.admin_url},
        "authority-privileges": {"AUTHORITY_DATABASE_URL": separated.url(separated.model.migrator)},
        "metrics": {"METRICS_TOKEN": ""},
        "environment": {"APP_ENV": "development"},
    }
    for check, override in cases.items():
        r = _run(["-m", "PE.ops.preflight", "--service", "weespas", *full], _env(separated, **{**base, **override}))
        assert r.returncode == 1 and _status_of(r.stdout, check) == "FAIL", (check, r.stdout, r.stderr[-1500:])
        assert "postgresql+psycopg2://" not in r.stdout
    r = _run(["-m", "PE.ops.preflight", "--service", "weespas", *full, "--expect-database", "commercial"],
             _env(separated, **base))
    assert r.returncode == 1 and _status_of(r.stdout, "database-identity") == "FAIL"
    # Settings that do not load (a remote production URL without verified TLS): config FAIL, the
    # database checks BLOCKED — not skipped, not passed.
    r = _run(["-m", "PE.ops.preflight", "--service", "weespas", *full],
             _env(separated, **{**base, "DATABASE_URL": "postgresql+psycopg2://weespas_app@db.example.invalid/weespas"}))
    assert r.returncode == 1 and _status_of(r.stdout, "config") == "FAIL" and "verify-full" in r.stdout
    assert _status_of(r.stdout, "schema") == "BLOCKED" and _status_of(r.stdout, "runtime-privileges") == "BLOCKED"
    status.write_text(json.dumps({"status": "ok", "local": "ok", "offsite": "ok", "recovery_point_epoch": _t.time() - 7200}))
    r = _run(["-m", "PE.ops.preflight", "--service", "weespas", *full], _env(separated, **base))
    assert r.returncode == 1 and _status_of(r.stdout, "backup") == "FAIL"
    status.write_text(json.dumps({"status": "ok", "local": "ok", "offsite": "not configured",
                                  "recovery_point_epoch": _t.time() - 60}))
    r = _run(["-m", "PE.ops.preflight", "--service", "weespas", *full], _env(separated, **base))
    assert r.returncode == 1 and _status_of(r.stdout, "backup-offsite") == "NOT VERIFIED"
    drill.write_text(json.dumps({"ok": False, "failed": "data", "finished_at": _t.time()}))
    r = _run(["-m", "PE.ops.preflight", "--service", "weespas", *full], _env(separated, **base))
    assert _status_of(r.stdout, "restore-drill") == "FAIL"


def test_the_server_check_reports_this_test_cluster(separated, tmp_path):
    """The host-level check on a real server: the throwaway test cluster runs with ssl off, trust
    authentication and default logging — exactly what production must not — and every one of those
    is reported (exit 1), and fed to the preflight as server-hardening FAIL."""
    out = tmp_path / "server.json"
    env = {**os.environ, "PYTHONPATH": _import_root(), "PE_DB_ADMIN_URL": separated.admin_url}
    r = subprocess.run([sys.executable, "-m", "PE.ops.db", "server-check", "--service", "weespas",
                        "--status-file", str(out)], env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 1, r.stdout + r.stderr
    st = json.loads(out.read_text())
    text_ = " ".join(st["findings"])
    for expect in ("ssl is 'off'", "uses trust", "log_connections is off", "log_disconnections is off"):
        assert expect in text_, (expect, st["findings"])
    from PE.ops import preflight
    import argparse
    res = preflight.Results()
    preflight.operational_checks(res, argparse.Namespace(
        backup_status=None, backup_max_age_s=3600, require_offsite=False, restore_drill_status=None,
        drill_max_age_s=86400, server_check_status=out, server_check_max_age_s=86400))
    assert res.status("server-hardening") == "FAIL"
