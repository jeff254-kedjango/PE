"""The real Alembic upgrade path on PostgreSQL, from data that already exists — and the M2 → M3
rollout with the PREVIOUS version's own code still running.

The production database's history is reproduced from git (read-only: `git archive`, no
worktree, nothing in the repository touched):

  1. c6d44bd (initial import): legacy tables created by that era's `create_all`, baseline
     stamped, that era's migrations applied — the way the live DB was built;
  2. fd5a483: its migrations → a9b0c1d2e3f4, then REPRESENTATIVE DATA written through that
     version's own models (users with various epochs / verification states, analytics sessions);
  3. 5653671 (M2, the previous release): its migrations → c5d6e7f8a9b0, then M2's own code signs
     devices in, revokes one, and its propagation worker builds the Redis enforcement store
     (incarnation + checkpoint) in a REAL Redis; plus a revocation left PENDING (store was down);
  4. the current tree: `alembic upgrade head` → d7e8f9a0b1c2 (M3) → e8f9a0b1c2d3 (append-only guards)
     → f9a0b1c2d3e4 (listing_building_identity, M5.2 Workstream 2)
     → a0b1c2d3e4f5 (property_documents + property_document_events)
     → b0c1d2e3f4a5 (append-only guard on property_document_events)
     → c1d2e3f4a5b6 (row-level security on the property documents; the access log).

Then: existing data intact; schema == models for the tables this work manages; the invariant
triggers bite; the session authority decides every pre-existing session correctly; and, with
M2's worker and M2 commerce's decision code (from git) run against the migrated database and the
same Redis, an un-upgraded instance can no longer vouch for the store — M2 commerce refuses every
token (503) instead of accepting one. Plus downgrade / re-upgrade, and "the app booted before the
migration ran".
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

REPO = Path(__file__).resolve().parents[3]
CURRENT_ROOT = None  # the import root of the running tests (PE → this repository)
NEW_TABLES = {"auth_sessions", "auth_revocation_events"}           # mapped by the current models
RETIRED_TABLES = {"auth_store_state", "auth_revocation_workers"}    # kept, fenced, unmapped
M2 = "5653671"


def _import_root() -> str:
    """The sys.path entry that provides `PE` (unresolved: PE may be a symlink to the checkout)."""
    for entry in sys.path:
        if entry and (Path(entry) / "PE" / "weespas" / "alembic.ini").exists():
            return entry
    raise RuntimeError("cannot find the import root of PE.weespas")


def _extract(rev: str, dest: Path, *paths: str) -> Path:
    """`git archive <rev> weespas [paths…]` into dest/PE/…; returns the import root (dest)."""
    if not shutil.which("git") or not (REPO / ".git").exists():
        pytest.skip("git history not available")
    (dest / "PE").mkdir(parents=True)
    data = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", rev, "weespas", *paths],
                          check=True, capture_output=True).stdout
    tar_path = dest / "src.tar"
    tar_path.write_bytes(data)
    with tarfile.open(tar_path) as tf:
        tf.extractall(dest / "PE")
    tar_path.unlink()
    return dest


# What a HISTORICAL release tree needs and the current environment no longer has (python-jose was
# removed on 2026-12-02): a stand-in on PyJWT, importable ONLY by a subprocess that runs such a tree.
# See legacy_release_compat/README.md.
LEGACY_RELEASE_COMPAT = str(Path(__file__).resolve().parent / "legacy_release_compat")


def _pythonpath(root: str) -> str:
    """`root` alone for the current tree; `root` + the stand-in directory for a historical one."""
    if Path(root).resolve() == Path(_import_root()).resolve():
        return root
    return os.pathsep.join([root, LEGACY_RELEASE_COMPAT])


def _env(url: str, root: str, **extra) -> dict:
    return {**os.environ, "PYTHONPATH": _pythonpath(root), "DATABASE_URL": url, "ALEMBIC_DATABASE_URL": url,
            "SECRET_KEY": secrets.token_urlsafe(48), "APP_ENV": "test",
            "REVOCATION_WORKER_ENABLED": "false", "LEGACY_STORE_FENCE_ON_STARTUP": "false",
            "PYTHONDONTWRITEBYTECODE": "1", **extra}


def _py(root: str, url: str, code: str, **extra) -> str:
    r = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], env=_env(url, root, **extra),
                       cwd=str(Path(root) / "PE" / "weespas"), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-3000:]
    return r.stdout


def _alembic(root: str, url: str, *args: str) -> str:
    r = subprocess.run([sys.executable, "-m", "alembic", *args], env=_env(url, root),
                       cwd=str(Path(root) / "PE" / "weespas"), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, (args, r.stdout[-2000:], r.stderr[-3000:])
    return r.stdout + r.stderr


@pytest.fixture
def history_db(pg_cluster, store, tmp_path_factory):
    """A database built the way production's was, up to M2 (the previous release), with data —
    including the Redis enforcement store M2 maintained."""
    name = "mig_" + uuid.uuid4().hex[:10]
    pg_cluster.admin(f"CREATE DATABASE {name}")
    url = pg_cluster.url(name)
    base = Path(tempfile.mkdtemp(prefix="wmig"))
    old = _extract("c6d44bd", base / "old")
    prev = _extract("fd5a483", base / "prev")
    m2 = _extract(M2, base / "m2", "commerce")

    managed = set(re.findall(r'"([a-z_]+)"', re.search(
        r"MANAGED_TABLES = \{(.*?)\}", (old / "PE/weespas/migrations/env.py").read_text(), re.S).group(1)))
    _py(str(old), url, f"""
        import PE.weespas.main  # registers the models of THAT revision
        from PE.weespas.core.database import Base, engine
        legacy = [t for t in Base.metadata.sorted_tables if t.name not in {sorted(managed)!r}]
        Base.metadata.create_all(engine, tables=legacy)
    """)
    # c6d44bd's MODELS already carry columns that its MIGRATIONS add to legacy tables (they
    # shipped together), so the live legacy tables pre-date them: drop exactly the columns the
    # migration chain adds to non-managed tables, and let the migrations add them back.
    added = []
    for f in sorted((old / "PE/weespas/migrations/versions").glob("*.py")):
        for tbl, col in re.findall(r"op\.add_column\(\s*['\"](\w+)['\"]\s*,\s*sa\.Column\(\s*['\"](\w+)['\"]",
                                   f.read_text()):
            if tbl not in managed:
                added.append((tbl, col))
    eng = create_engine(url)
    with eng.begin() as c:
        for tbl, col in added:
            c.execute(text(f'ALTER TABLE "{tbl}" DROP COLUMN IF EXISTS "{col}"'))
    eng.dispose()
    assert added, "expected the old chain to add columns to legacy tables"
    _alembic(str(old), url, "stamp", "25fdd2cab350")
    _alembic(str(old), url, "upgrade", "head")
    _alembic(str(prev), url, "upgrade", "head")
    assert "a9b0c1d2e3f4" in _alembic(str(prev), url, "current")

    # Representative data, written by the previous revision's own models.
    _py(str(prev), url, """
        from datetime import datetime, timezone
        import uuid
        from PE.weespas.core.database import SessionLocal
        from PE.weespas.models.user import User
        from PE.weespas.models.analytics import UserSession
        db = SessionLocal()
        now = datetime.now(timezone.utc)
        for i, (epoch, verified, active) in enumerate([(0, True, True), (3, True, True),
                                                       (1, False, True), (0, True, False)]):
            db.add(User(id=f"user-{i}", name=f"Existing {i}", email=f"existing{i}@example.com",
                        phone=f"+25470000000{i}", hashed_password="$2b$12$" + "x" * 53,
                        auth_epoch=epoch, is_active=active,
                        phone_verified_at=now if verified else None))
        db.commit()
        for i in range(3):
            db.add(UserSession(session_token=uuid.uuid4().hex, user_id=f"user-{i % 2}",
                               user_agent="Mozilla/5.0 legacy"))
        db.commit()
        db.close()
    """)

    # M2: its migrations, then its own code — device sessions, a revocation, its worker
    # building the store — against a real Redis.
    _alembic(str(m2), url, "upgrade", "head")
    assert "c5d6e7f8a9b0" in _alembic(str(m2), url, "current")
    out = _py(str(m2), url, """
        from datetime import datetime, timezone
        from PE.weespas.core.database import SessionLocal
        from PE.weespas.models.auth_session import AuthSession
        from PE.weespas.models.revocation_outbox import RevocationEvent
        from PE.weespas.services import revocation_outbox as outbox, session_service
        db = SessionLocal()
        a = session_service.create_session(db, "user-0", user_agent="m2-A").id
        b = session_service.create_session(db, "user-0", user_agent="m2-B").id
        c = session_service.create_session(db, "user-0", user_agent="m2-C").id
        assert outbox.verify_and_checkpoint(db, worker_id="m2").checkpoint
        assert session_service.revoke(db, "user-0", b).propagation == "complete"
        # C: revoked while the store was unreachable — committed, event still PENDING.
        now = datetime.now(timezone.utc)
        db.query(AuthSession).filter(AuthSession.id == c).update({AuthSession.revoked_at: now})
        outbox.record_session_revoked(db, "user-0", c)
        db.commit()
        assert outbox.verify_and_checkpoint(db, worker_id="m2").checkpoint
        print(a, b, c)
    """, AUTH_EPOCH_REDIS_URL=store.url())
    a, b, c = out.split()
    yield url, str(base), name, dict(a=a, b=b, c=c, m2=str(m2))
    shutil.rmtree(base, ignore_errors=True)
    pg_cluster.admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def _snapshot(url):
    eng = create_engine(url)
    with eng.connect() as c:
        users = c.execute(text("SELECT id, name, email, phone, auth_epoch, is_active, "
                               "phone_verified_at IS NOT NULL FROM users ORDER BY id")).all()
        sessions = c.execute(text("SELECT session_token, user_id, user_agent FROM user_sessions "
                                  "ORDER BY session_token")).all()
        devices = c.execute(text("SELECT id, user_id, user_agent, revoked_at FROM auth_sessions "
                                 "ORDER BY id")).all()
    eng.dispose()
    return users, sessions, devices


def _m2_commerce_decision(m2_root: str, url: str, store, sub: str, sid: str) -> str:
    """M2 commerce's OWN decision code (services/auth_epoch.is_current at 5653671) on the store:
    what an un-upgraded commerce instance answers for a token of (sub, sid)."""
    out = _py(m2_root, url, f"""
        from PE.commerce.services import auth_epoch
        try:
            print("accept" if auth_epoch.is_current({sub!r}, {{"sub": {sub!r}, "sid": {sid!r}, "ae": 0}})
                  else "refuse")
        except auth_epoch.EpochStoreUnavailable:
            print("unavailable")
    """, COMMERCE_AUTH_EPOCH_REDIS_URL=store.url(), DATABASE_URL="sqlite://")
    return out.strip().splitlines()[-1]


def _decide(SM, sub, sid):
    from PE.weespas.services import session_authority
    with SM() as db:
        try:
            session_authority.decide(db, {"sub": sub, "sid": sid, "ae": 0})
            return "accept"
        except session_authority.SessionRejected:
            return "refuse"


def test_upgrade_from_m2_with_existing_data_and_m2_still_running(history_db, store):
    url, _, _, s = history_db
    root = _import_root()
    before = _snapshot(url)
    assert len(before[0]) == 4 and len(before[1]) == 3 and len(before[2]) == 3
    r = store.client()
    # The pre-M3 world: M2 commerce ACCEPTS A (marker "active", checkpoint "ok") and refuses B.
    assert r.get("pe:auth_store:checkpoint") == "ok"
    assert _m2_commerce_decision(s["m2"], url, store, "user-0", s["a"]) == "accept"
    assert _m2_commerce_decision(s["m2"], url, store, "user-0", s["b"]) == "refuse"
    # ...and the M2 bounded window: C is revoked in the database, its event PENDING, and M2
    # commerce still accepts it (the marker says "active").
    assert _m2_commerce_decision(s["m2"], url, store, "user-0", s["c"]) == "accept"

    _alembic(root, url, "upgrade", "head")
    assert "d2e3f4a5b6c7 (head)" in _alembic(root, url, "current")

    # Existing data untouched.
    assert _snapshot(url) == before
    eng = create_engine(url)
    insp = inspect(eng)
    assert (NEW_TABLES | RETIRED_TABLES) <= set(insp.get_table_names())   # nothing dropped
    with eng.connect() as c:
        ev = c.execute(text("SELECT sid, published_at IS NOT NULL FROM auth_revocation_events "
                            "WHERE kind = 'session_revoked' ORDER BY sid")).all()
        assert sorted(ev) == sorted([(s["b"], True), (s["c"], True)])       # nothing left pending
        assert c.execute(text("SELECT incarnation FROM auth_store_state")).scalar() is None
        triggers = {t for (t,) in c.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"))}
    assert {"pe_auth_sessions_guard", "pe_users_auth_epoch_guard", "pe_legacy_auth_store_retired"} <= triggers

    # Schema == models, for everything this work maps.
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    import PE.weespas.main  # noqa: F401
    from PE.weespas.core.database import Base
    with eng.connect() as c:
        diffs = compare_metadata(MigrationContext.configure(c, opts={
            "include_object": lambda o, n, t, r_, ct: (t != "table" or n in NEW_TABLES) and
                                                      (getattr(o, "table", None) is None or o.table.name in NEW_TABLES),
            "compare_type": True}), Base.metadata)
    assert diffs == [], diffs
    assert {fk["referred_table"]: fk["options"].get("ondelete") for fk in insp.get_foreign_keys("auth_sessions")} \
        == {"users": "CASCADE"}

    # The authority decides every pre-existing session from the migrated rows.
    SM = sessionmaker(bind=eng)
    assert _decide(SM, "user-0", s["a"]) == "accept"
    assert _decide(SM, "user-0", s["b"]) == "refuse"
    assert _decide(SM, "user-0", s["c"]) == "refuse"           # the one M2 had not delivered
    with eng.connect() as c:                                   # and the invariants bite
        with pytest.raises(Exception, match="stays revoked"):
            c.execute(text("UPDATE auth_sessions SET revoked_at = NULL WHERE id = :c"), {"c": s["c"]})

    # An M2 Weespas instance still running its worker during the rollout cannot vouch for the
    # store any more: its recovery write is refused by the fence, and its first step deletes
    # the checkpoint — so M2 commerce now refuses EVERY token, A included (503, fail closed).
    out = subprocess.run([sys.executable, "-c", textwrap.dedent("""
        from PE.weespas.core.database import SessionLocal
        from PE.weespas.workers.revocation_worker import run_cycle
        try:
            print(run_cycle(SessionLocal, "m2-still-running"))
        except Exception as exc:
            print("cycle failed:", type(exc).__name__, str(exc).splitlines()[0])
    """)], env=_env(url, s["m2"], AUTH_EPOCH_REDIS_URL=store.url()), cwd=s["m2"] + "/PE/weespas",
        capture_output=True, text=True, timeout=120)
    assert "auth_store_state is retired" in out.stdout + out.stderr, out.stdout + out.stderr
    assert r.get("pe:auth_store:checkpoint") is None
    for sid in (s["a"], s["b"], s["c"]):
        assert _m2_commerce_decision(s["m2"], url, store, "user-0", sid) == "unavailable"
    # The operator step retires it too (idempotent), and the M3 lifecycle runs on this schema.
    from PE.weespas.services import revocation_outbox, session_service
    assert revocation_outbox.fence_legacy_store(r) == "absent"
    with SM() as db:
        new = session_service.create_session(db, "user-1", user_agent="after upgrade").id
        assert session_service.revoke(db, "user-1", new).outcome == session_service.REVOKED
        assert session_service.revoke(db, "user-2", s["a"]).found is False   # not theirs
    assert _decide(SM, "user-1", new) == "refuse"
    eng.dispose()


def test_downgrade_and_reupgrade_keep_existing_data(history_db):
    url, _, _, _ = history_db
    root = _import_root()
    before = _snapshot(url)
    _alembic(root, url, "upgrade", "head")
    _alembic(root, url, "downgrade", "c5d6e7f8a9b0")
    eng = create_engine(url)
    with eng.connect() as c:
        triggers = {t for (t,) in c.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"))}
        assert not triggers & {"pe_auth_sessions_guard", "pe_users_auth_epoch_guard", "pe_legacy_auth_store_retired"}
        c.execute(text("UPDATE auth_store_state SET incarnation = 'm2-again'"))   # M2 works again
        c.commit()
    assert _snapshot(url) == before
    _alembic(root, url, "upgrade", "head")
    assert _snapshot(url) == before
    with eng.connect() as c:
        assert c.execute(text("SELECT incarnation FROM auth_store_state")).scalar() is None
    eng.dispose()


def test_an_app_boot_before_the_migration_does_not_break_it(history_db):
    """main.py runs create_all at startup. If the new version booted before `alembic upgrade`
    (wrong order), its create_all already installs the invariant triggers: the migration must
    still complete (idempotent) and add the fence."""
    url, _, _, _ = history_db
    root = _import_root()
    _py(root, url, """
        import PE.weespas.main
        from PE.weespas.core.database import create_tables
        create_tables()
    """)
    _alembic(root, url, "upgrade", "head")
    assert "d2e3f4a5b6c7 (head)" in _alembic(root, url, "current")
    eng = create_engine(url)
    with eng.connect() as c:
        triggers = {t for (t,) in c.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"))}
    assert {"pe_auth_sessions_guard", "pe_users_auth_epoch_guard", "pe_legacy_auth_store_retired"} <= triggers
    eng.dispose()


def test_the_migration_and_the_models_install_the_same_invariants():
    """The migration inlines its SQL (it must not import application code); it must stay the
    SQL models/auth_invariants.py installs on a fresh database."""
    import importlib.util
    from PE.weespas.models import auth_invariants
    path = REPO / "weespas/migrations/versions/d7e8f9a0b1c2_authoritative_session_authorization.py"
    spec = importlib.util.spec_from_file_location("m3_migration", path)
    mod = importlib.util.module_from_spec(spec)
    import alembic  # noqa: F401  (the module imports `from alembic import op`)
    spec.loader.exec_module(mod)
    assert mod._PG_FUNCTIONS == auth_invariants.PG_FUNCTIONS
    assert mod._PG_TRIGGERS == auth_invariants.PG_TRIGGERS
    assert mod._SQLITE_TRIGGERS == auth_invariants.SQLITE_TRIGGERS
