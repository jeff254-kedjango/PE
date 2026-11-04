"""Revocation propagation: fast checks on SQLite + the private test Redis (tests/conftest.py).

The PostgreSQL guarantees (SKIP LOCKED, row locks, killed processes, migrations) and the real
store failure modes (flush, restart, stale snapshot) are in tests/postgres/. These pin the
pieces that do not depend on the database engine: health reporting, the worker thread's
lifecycle and resilience, the operator tool, and that outage handling never discards events.
"""
from datetime import datetime, timedelta, timezone

from PE.weespas.core.config import settings
from PE.weespas.models.revocation_outbox import RevocationEvent, RevocationWorker
from PE.weespas.services import revocation_outbox as outbox
from PE.weespas.services import session_service
from tests.auth_helpers import make_user
from tests.test_auth_flows import ctx  # noqa: F401  (fixture)


def _health(ctx):
    return ctx.client.get("/health/revocation")


def _user_with_session(ctx):
    with ctx.SM() as db:
        uid = make_user(db).id
        sid = session_service.create_session(db, uid).id
    return uid, sid


def test_health_reports_ok_only_once_the_store_is_verified_and_a_worker_is_alive(ctx):
    r = _health(ctx)
    assert r.status_code == 503
    assert "store checkpoint missing (recovery in progress or worker not running)" in r.json()["problems"]
    assert "no live propagation worker" in r.json()["problems"]
    from PE.weespas.workers.revocation_worker import run_cycle
    res = run_cycle(ctx.SM, "health-worker")
    assert res["store"] in ("verified", "recovered") and res["checkpoint"]
    r = _health(ctx)
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["status"] == "ok" and body["store_checkpoint"] == "valid"
    assert body["workers_alive"] == 1 and body["pending_events"] == 0
    assert "token" not in r.text.lower()                      # counts only


def test_health_names_overdue_and_stuck_events(ctx, monkeypatch):
    from PE.weespas.workers.revocation_worker import run_cycle
    uid, sid = _user_with_session(ctx)
    run_cycle(ctx.SM, "w")
    monkeypatch.setattr(settings, "revocation_stuck_after_attempts", 2)
    with ctx.SM() as db:
        db.add(RevocationEvent(kind="bogus", user_id=uid, attempts=3,
                               created_at=datetime.now(timezone.utc) - timedelta(minutes=10),
                               next_attempt_at=datetime.now(timezone.utc) + timedelta(hours=1)))
        db.commit()
    run_cycle(ctx.SM, "w")                                    # withholds the checkpoint
    body = _health(ctx).json()
    assert {"revocation propagation overdue", "stuck revocation events"} <= set(body["problems"])
    assert body["store_checkpoint"] == "missing" and body["oldest_pending_age_s"] >= 590


def test_the_worker_thread_survives_failures_and_stops_cleanly(ctx, monkeypatch):
    from PE.weespas.workers import revocation_worker as rw
    calls = {"n": 0}
    real = rw.run_cycle

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("database unreachable (injected)")
        return real(*a, **k)

    monkeypatch.setattr(rw, "run_cycle", flaky)
    monkeypatch.setattr(settings, "revocation_worker_max_backoff_s", 0.2)
    w = rw.RevocationWorker(ctx.SM, interval_s=0.05)
    w.start()
    deadline = datetime.now() + timedelta(seconds=10)
    while calls["n"] < 4 and datetime.now() < deadline:
        w._stop_event.wait(0.05)
    w.stop()
    assert not w.is_alive() and calls["n"] >= 4
    with ctx.SM() as db:
        hb = db.get(RevocationWorker, w.worker_id)
        assert hb is not None and hb.last_cycle_ok is True


def test_the_worker_is_not_started_when_disabled(monkeypatch):
    from PE.weespas.workers import revocation_worker as rw
    monkeypatch.setattr(settings, "revocation_worker_enabled", False)
    assert rw.start_in_process() is None


def test_an_outage_releases_events_without_penalty(ctx):
    uid, sid = _user_with_session(ctx)
    with ctx.SM() as db:
        db.query(session_service.AuthSession).filter_by(id=sid).update(
            {"revoked_at": datetime.now(timezone.utc)})
        outbox.record_session_revoked(db, uid, sid)
        db.commit()

    class Down:
        def eval(self, *a, **k):
            from redis.exceptions import ConnectionError
            raise ConnectionError("store unreachable (injected)")

    with ctx.SM() as db:
        try:
            outbox.drain_once(db, "w", client=Down())
            raise AssertionError("expected StoreUnreachable")
        except outbox.StoreUnreachable:
            pass
        ev = db.query(RevocationEvent).one()
        assert ev.published_at is None and ev.attempts == 0 and ev.locked_by is None
        assert outbox._aware(ev.next_attempt_at) <= datetime.now(timezone.utc)
        assert outbox.drain_once(db, "w").published == 1     # store back: delivered at once


def test_operator_tool_reports_a_sessions_enforcement(ctx, capsys, monkeypatch):
    import json
    from PE.weespas.scripts import revocation_status
    uid, sid = _user_with_session(ctx)
    with ctx.SM() as db:
        assert session_service.revoke(db, uid, sid).propagation == "complete"
    monkeypatch.setattr("PE.weespas.core.database.SessionLocal", ctx.SM)
    assert revocation_status.main(["--sid", sid]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["store_marker"] == "revoked" and out["enforced_downstream"] is True
    assert out["event"]["published"] is True
