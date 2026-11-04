"""The real Alembic upgrade path on PostgreSQL, from data that already exists.

The production database's history is reproduced from git (read-only: `git archive`, no
worktree, nothing in the repository touched):

  1. c6d44bd (initial import): legacy tables created by that era's `create_all`, baseline
     stamped, that era's migrations applied — the way the live DB was built;
  2. fd5a483 (the previous application revision): its migrations → head a9b0c1d2e3f4,
     then REPRESENTATIVE DATA written through that version's own models (users with various
     epochs / verification states, analytics sessions);
  3. the current tree: `alembic upgrade head` (b1c2d3e4f5a6 auth_sessions, c5d6e7f8a9b0
     revocation outbox) — with a session revoked between the two, to prove the backfill.

Then: existing data intact; schema == models for every table this work manages (columns,
types, nullability, indexes incl. the partial ones, FKs incl. ON DELETE); the full session
lifecycle and outbox processing on the MIGRATED schema against a real Redis; downgrade and
re-upgrade; and the "app booted before the migration ran" ordering.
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
NEW_TABLES = {"auth_sessions", "auth_revocation_events", "auth_store_state", "auth_revocation_workers"}


def _import_root() -> str:
    """The sys.path entry that provides `PE` (unresolved: PE may be a symlink to the checkout)."""
    for entry in sys.path:
        if entry and (Path(entry) / "PE" / "weespas" / "alembic.ini").exists():
            return entry
    raise RuntimeError("cannot find the import root of PE.weespas")


def _extract(rev: str, dest: Path) -> Path:
    """`git archive <rev> weespas` into dest/PE/weespas; returns the import root (dest)."""
    if not shutil.which("git") or not (REPO / ".git").exists():
        pytest.skip("git history not available")
    (dest / "PE").mkdir(parents=True)
    data = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", rev, "weespas"],
                          check=True, capture_output=True).stdout
    tar_path = dest / "src.tar"
    tar_path.write_bytes(data)
    with tarfile.open(tar_path) as tf:
        tf.extractall(dest / "PE")
    tar_path.unlink()
    return dest


def _env(url: str, root: str) -> dict:
    return {**os.environ, "PYTHONPATH": root, "DATABASE_URL": url, "ALEMBIC_DATABASE_URL": url,
            "SECRET_KEY": secrets.token_urlsafe(48), "APP_ENV": "test",
            "REVOCATION_WORKER_ENABLED": "false", "PYTHONDONTWRITEBYTECODE": "1"}


def _py(root: str, url: str, code: str) -> str:
    r = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], env=_env(url, root),
                       cwd=str(Path(root) / "PE" / "weespas"), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-3000:]
    return r.stdout


def _alembic(root: str, url: str, *args: str) -> str:
    r = subprocess.run([sys.executable, "-m", "alembic", *args], env=_env(url, root),
                       cwd=str(Path(root) / "PE" / "weespas"), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, (args, r.stdout[-2000:], r.stderr[-3000:])
    return r.stdout + r.stderr


@pytest.fixture
def history_db(pg_cluster, tmp_path_factory):
    """A database built the way production's was, up to the previous revision, with data."""
    name = "mig_" + uuid.uuid4().hex[:10]
    pg_cluster.admin(f"CREATE DATABASE {name}")
    url = pg_cluster.url(name)
    base = Path(tempfile.mkdtemp(prefix="wmig"))
    old = _extract("c6d44bd", base / "old")
    prev = _extract("fd5a483", base / "prev")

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
    yield url, str(base), name
    shutil.rmtree(base, ignore_errors=True)
    pg_cluster.admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def _snapshot(url):
    eng = create_engine(url)
    with eng.connect() as c:
        users = c.execute(text("SELECT id, name, email, phone, auth_epoch, is_active, "
                               "phone_verified_at IS NOT NULL FROM users ORDER BY id")).all()
        sessions = c.execute(text("SELECT session_token, user_id, user_agent FROM user_sessions "
                                  "ORDER BY session_token")).all()
    eng.dispose()
    return users, sessions


def test_upgrade_from_the_previous_revision_with_existing_data(history_db, store, monkeypatch):
    url, _, _ = history_db
    root = _import_root()
    before = _snapshot(url)
    assert len(before[0]) == 4 and len(before[1]) == 3

    # Step 1: b1c2d3e4f5a6 only, then a session revoked by the per-device code BEFORE the outbox.
    _alembic(root, url, "upgrade", "b1c2d3e4f5a6")
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("INSERT INTO auth_sessions (id, user_id, created_at, revoked_at) VALUES "
                       "('pre-outbox-revoked', 'user-1', now(), now()), "
                       "('pre-outbox-active', 'user-1', now(), NULL)"))
    # Step 2: the outbox migration.
    _alembic(root, url, "upgrade", "head")
    assert "c5d6e7f8a9b0 (head)" in _alembic(root, url, "current")

    # Existing data untouched.
    assert _snapshot(url) == before
    insp = inspect(eng)
    assert NEW_TABLES <= set(insp.get_table_names())
    with eng.connect() as c:
        ev = c.execute(text("SELECT kind, user_id, sid, published_at FROM auth_revocation_events")).all()
    assert ev == [("session_revoked", "user-1", "pre-outbox-revoked", None)]   # backfilled, pending

    # Schema == models, for everything this work manages.
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    import PE.weespas.main  # noqa: F401
    from PE.weespas.core.database import Base
    with eng.connect() as c:
        diffs = compare_metadata(MigrationContext.configure(c, opts={
            "include_object": lambda o, n, t, r, ct: (t != "table" or n in NEW_TABLES) and
                                                     (getattr(o, "table", None) is None or o.table.name in NEW_TABLES),
            "compare_type": True}), Base.metadata)
    assert diffs == [], diffs
    cols = {c["name"]: c for c in insp.get_columns("auth_revocation_events")}
    assert not cols["kind"]["nullable"] and not cols["created_at"]["nullable"]
    assert cols["published_at"]["nullable"] and cols["attempts"]["default"] in ("0", "'0'::integer", "0::integer")
    assert {fk["referred_table"]: fk["options"].get("ondelete") for fk in insp.get_foreign_keys("auth_sessions")} \
        == {"users": "CASCADE"}
    assert insp.get_foreign_keys("auth_revocation_events") == []              # deliberately none
    idx = {i["name"]: i for i in insp.get_indexes("auth_revocation_events")}
    assert idx["uq_auth_revocation_events_session"]["unique"]
    assert "published_at IS NULL" in (idx["ix_auth_revocation_events_pending"]["dialect_options"]
                                      .get("postgresql_where") or "")
    with eng.connect() as c:                                                  # the unique index bites
        with pytest.raises(Exception):
            c.execute(text("INSERT INTO auth_revocation_events (kind, user_id, sid, created_at, "
                           "attempts, next_attempt_at) VALUES ('session_revoked', 'user-1', "
                           "'pre-outbox-revoked', now(), 0, now())"))

    # The whole lifecycle on the MIGRATED schema, against a real store.
    from PE.weespas.services import revocation_outbox as outbox, session_service
    SM = sessionmaker(bind=eng)
    with SM() as db:
        chk = outbox.verify_and_checkpoint(db, worker_id="mig")              # replays the backfill
        assert chk.status == "recovered"
        assert outbox.drain_once(db, "mig").published == 1
        assert store.client().get("pe:auth_session:pre-outbox-revoked") == "revoked"
        new = session_service.create_session(db, "user-1", user_agent="after upgrade")
        assert {s.id for s in session_service.list_active(db, "user-1")} == {"pre-outbox-active", new.id}
        assert session_service.revoke(db, "user-1", new.id).propagation == "complete"
        assert session_service.revoke(db, "user-2", "pre-outbox-active").found is False   # not theirs
        assert outbox.verify_and_checkpoint(db, worker_id="mig").status == "verified"
    eng.dispose()


def test_downgrade_and_reupgrade_keep_existing_data(history_db):
    url, _, _ = history_db
    root = _import_root()
    before = _snapshot(url)
    _alembic(root, url, "upgrade", "head")
    _alembic(root, url, "downgrade", "a9b0c1d2e3f4")
    eng = create_engine(url)
    assert not (NEW_TABLES & set(inspect(eng).get_table_names()))
    assert _snapshot(url) == before
    _alembic(root, url, "upgrade", "head")
    assert NEW_TABLES <= set(inspect(eng).get_table_names())
    assert _snapshot(url) == before
    eng.dispose()


def test_an_app_boot_before_the_migration_does_not_break_it(history_db):
    """main.py runs create_all at startup. If the new version booted before `alembic upgrade`
    (wrong order), the tables already exist: the migrations must still complete."""
    url, _, _ = history_db
    root = _import_root()
    _py(root, url, """
        import PE.weespas.main
        from PE.weespas.core.database import create_tables
        create_tables()
    """)
    _alembic(root, url, "upgrade", "head")
    assert "c5d6e7f8a9b0 (head)" in _alembic(root, url, "current")
