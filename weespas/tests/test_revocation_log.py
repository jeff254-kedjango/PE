"""The revocation log, authority health, the operator tool, and the retirement of the pre-M3
Redis enforcement store (services/revocation_outbox.py, SECURITY.md §11.12).

Runs on SQLite + the private test Redis (tests/conftest.py). The database-engine guarantees
(row locks, a hot standby, timeouts, migrations, a real pre-M3 snapshot) are in tests/postgres/;
the cross-service proof with real processes is dev/e2e/downstream_revocation_e2e.py.
"""
import json

from redis import Redis

from PE.weespas.core.config import settings
from PE.weespas.models.revocation_outbox import KIND_EPOCH_RAISED, KIND_SESSION_REVOKED, RevocationEvent
from PE.weespas.services import revocation_outbox as log
from PE.weespas.services import session_service
from PE.weespas.services.auth_service import revoke_all_tokens
from PE.weespas.models.user import User
from tests.auth_helpers import make_user
from tests.test_auth_flows import ctx  # noqa: F401  (fixture)


def _user_with_session(ctx):
    with ctx.SM() as db:
        uid = make_user(db).id
        sid = session_service.create_session(db, uid).id
    return uid, sid


def test_every_revocation_is_logged_in_its_own_transaction_with_nothing_to_deliver(ctx):
    uid, sid = _user_with_session(ctx)
    with ctx.SM() as db:
        assert session_service.revoke(db, uid, sid).outcome == session_service.REVOKED
        revoke_all_tokens(db, db.get(User, uid))
        db.commit()
        rows = db.query(RevocationEvent).filter(RevocationEvent.user_id == uid).all()
    assert sorted(r.kind for r in rows) == sorted([KIND_SESSION_REVOKED, KIND_EPOCH_RAISED])
    # Written already "published": no worker, no queue — enforcement is the authority's read.
    assert all(r.published_at is not None and r.locked_by is None for r in rows)
    assert next(r for r in rows if r.kind == KIND_EPOCH_RAISED).epoch == 1


def test_authority_health_is_the_database_and_nothing_else(ctx):
    r = ctx.client.get("/health/authority")
    assert r.status_code == 200 and r.json()["status"] == "ok" and r.json()["database"] == "ok"
    ctx.redis.flushdb()                               # Redis has no part in it
    assert ctx.client.get("/health/authority").status_code == 200
    # The pre-M3 readiness probe path answers the same.
    assert ctx.client.get("/health/revocation").json() == ctx.client.get("/health/authority").json()
    assert "token" not in r.text.lower()


def test_authority_health_is_503_when_no_decision_can_be_taken(ctx, monkeypatch):
    from sqlalchemy.exc import OperationalError
    from PE.weespas.services import session_authority

    def down(db):
        raise OperationalError("SELECT 1", {}, Exception("connection refused (injected)"))

    monkeypatch.setattr(session_authority, "primary_reachable", down)
    r = ctx.client.get("/health/authority")
    assert r.status_code == 503 and r.json()["status"] == "unavailable"


def test_the_legacy_checkpoint_is_retired_and_reported(ctx):
    """A pre-M3 commerce / InSAR honours tokens only while pe:auth_store:checkpoint exists:
    fencing deletes it (it then refuses everything), and the status says whether it is back."""
    r: Redis = ctx.redis
    r.set(log.LEGACY_CHECKPOINT_KEY, "ok", px=30_000)
    assert log.legacy_store_status(r) == "PRESENT"
    assert log.fence_legacy_store(r) == "removed"
    assert not r.exists(log.LEGACY_CHECKPOINT_KEY)
    assert log.fence_legacy_store(r) == "absent" and log.legacy_store_status(r) == "absent"


def test_an_unreachable_legacy_store_never_raises(monkeypatch):
    monkeypatch.setattr(settings, "auth_epoch_redis_url", "redis://127.0.0.1:1/0")
    assert log.fence_legacy_store() == "unreachable"
    assert log.legacy_store_status() == "unreachable"


def test_startup_fences_the_legacy_store(ctx, monkeypatch):
    from fastapi.testclient import TestClient
    from PE.weespas.main import app
    calls = []
    monkeypatch.setattr(log, "fence_legacy_store", lambda *a, **k: calls.append(1) or "absent")
    monkeypatch.setattr(settings, "legacy_store_fence_on_startup", True)
    with TestClient(app):
        pass
    assert calls == [1]


def test_operator_tool_reports_a_sessions_state(ctx, capsys, monkeypatch):
    from PE.weespas.scripts import revocation_status
    uid, sid = _user_with_session(ctx)
    monkeypatch.setattr("PE.weespas.core.database.AuthoritySession", ctx.SM)
    monkeypatch.setattr(log, "_legacy_store", lambda: ctx.redis)
    assert revocation_status.main(["--sid", sid]) == 1          # still signed in
    assert json.loads(capsys.readouterr().out)["refused_everywhere"] is False
    with ctx.SM() as db:
        session_service.revoke(db, uid, sid)
    assert revocation_status.main(["--sid", sid]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["refused_everywhere"] is True and out["revocation_recorded"] is True
    ctx.redis.set(log.LEGACY_CHECKPOINT_KEY, "ok")
    assert revocation_status.main([]) == 1                      # legacy checkpoint present
    assert json.loads(capsys.readouterr().out)["legacy_store_checkpoint"] == "PRESENT"
    assert revocation_status.main(["--fence-legacy-store"]) == 0
    assert json.loads(capsys.readouterr().out) == {"legacy_store_checkpoint": "removed", "now": "absent"}
    assert revocation_status.main([]) == 0


def test_the_retired_worker_entry_point_fences_and_exits_cleanly(monkeypatch):
    from PE.weespas.workers import revocation_worker
    calls = []
    monkeypatch.setattr(log, "fence_legacy_store", lambda *a, **k: calls.append(1) or "removed")
    assert revocation_worker.main([]) == 0 and calls == [1]


def test_an_existing_env_with_retired_settings_still_boots_and_says_so(tmp_path, monkeypatch):
    """Upgrading must not crash-loop on an old .env (unknown keys are refused): the retired
    propagation settings are accepted, ignored, and reported."""
    from PE.weespas.core.config import Settings
    env = tmp_path / ".env"
    env.write_text("REVOCATION_WORKER_INTERVAL_S=2\nAUTH_STORE_CHECKPOINT_TTL_S=30\n")
    monkeypatch.chdir(tmp_path)
    s = Settings(database_url="sqlite://", secret_key="k" * 40, app_env="test")
    assert s.retired_settings_in_use == ["REVOCATION_WORKER_INTERVAL_S", "AUTH_STORE_CHECKPOINT_TTL_S"]
