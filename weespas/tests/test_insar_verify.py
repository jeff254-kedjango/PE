"""Background InSAR footprint-verification of a listing (services.insar_verify_tasks).

Exercises the `_verify` core (the Celery wrapper only adds the retry + dedupe lock):
  1. each coverage maps to the right verification_status (identity map);
  2. a delivered notification lands in the UPLOADER's inbox on monitored/not_monitored;
  3. 'unavailable' is honest — status set, but NO notification (re-verifiable, not final);
  4. notify=False (backfill) never creates a notification;
  5. a listing with no address resolves to not_monitored, never silently 'safe'.

`resolve_and_link` is monkeypatched so the test needs no InSAR DuckDB — we assert the
task's branching, not the spatial resolve (covered by the resolver's own tests).
"""
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.weespas.core.database import Base
from PE.weespas.models.user import User, UserRole
from PE.weespas.models.property import (
    Property, Address, PropertyCategory, PropertyListingType,
    VERIFICATION_MONITORED, VERIFICATION_NOT_MONITORED, VERIFICATION_UNAVAILABLE,
)
from PE.weespas.models.notification import Notification
from PE.weespas.services import insar_verify_tasks, insar_resolver, notification_service
from PE.weespas.services.insar_resolver import ResolveResult


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    s = Session()
    yield s
    s.close()


def _user(db):
    u = User(
        id=str(uuid.uuid4()), name="agent", email=f"{uuid.uuid4().hex}@t.co",
        phone=f"+2547{uuid.uuid4().int % 100000000:08d}",
        hashed_password="x", role=UserRole.AGENT,
    )
    db.add(u)
    db.commit()
    return u


def _listing(db, *, with_address=True):
    cat = PropertyCategory(id=str(uuid.uuid4()), name="House", slug=f"house-{uuid.uuid4().hex[:6]}")
    db.add(cat)
    db.flush()
    p = Property(
        id=str(uuid.uuid4()), title="Test home", price=1000, currency="KES",
        listing_type=PropertyListingType.SALE, category_id=cat.id,
    )
    if with_address:
        p.address = Address(location_name="x", latitude=-1.28, longitude=36.82)
    db.add(p)
    db.commit()
    return p


def _patch_resolve(monkeypatch, result: ResolveResult):
    # The resolver now also receives category/title/description/size_numeric for
    # disambiguation — accept **kwargs so the fake matches the real signature.
    def _fake(db, *, listing_id, lat, lon, **kwargs):
        return result
    monkeypatch.setattr(insar_verify_tasks.insar_resolver, "resolve_and_link", _fake)


def test_monitored_sets_status_and_notifies(db, monkeypatch):
    u = _user(db)
    p = _listing(db)
    _patch_resolve(monkeypatch, ResolveResult(
        coverage=insar_resolver.COVERAGE_MONITORED, aoi_code="south_c",
        insar_building_id=1, danger_level=2, match_method="pip", match_confidence=1.0,
    ))
    coverage = insar_verify_tasks._verify(db, listing_id=p.id, recipient_user_id=u.id, notify=True)

    assert coverage == VERIFICATION_MONITORED
    assert db.get(Property, p.id).verification_status == VERIFICATION_MONITORED
    assert db.get(Property, p.id).verified_at is not None
    notes = notification_service.list_for_user(db, u.id)
    assert len(notes) == 1 and "grid" in notes[0].title.lower()
    assert notes[0].link == f"/properties/{p.id}"


def test_not_monitored_sets_status_and_notifies(db, monkeypatch):
    u = _user(db)
    p = _listing(db)
    _patch_resolve(monkeypatch, ResolveResult(coverage=insar_resolver.COVERAGE_NOT_MONITORED))
    coverage = insar_verify_tasks._verify(db, listing_id=p.id, recipient_user_id=u.id, notify=True)

    assert coverage == VERIFICATION_NOT_MONITORED
    assert db.get(Property, p.id).verification_status == VERIFICATION_NOT_MONITORED
    assert notification_service.unread_count(db, u.id) == 1


def test_unavailable_sets_status_but_does_not_notify(db, monkeypatch):
    u = _user(db)
    p = _listing(db)
    _patch_resolve(monkeypatch, ResolveResult(coverage=insar_resolver.COVERAGE_UNAVAILABLE))
    coverage = insar_verify_tasks._verify(db, listing_id=p.id, recipient_user_id=u.id, notify=True)

    # Honest: status records the outage, but we send NO notification (not a final answer).
    assert coverage == VERIFICATION_UNAVAILABLE
    assert db.get(Property, p.id).verification_status == VERIFICATION_UNAVAILABLE
    assert notification_service.unread_count(db, u.id) == 0


def test_backfill_mode_never_notifies(db, monkeypatch):
    u = _user(db)
    p = _listing(db)
    _patch_resolve(monkeypatch, ResolveResult(
        coverage=insar_resolver.COVERAGE_MONITORED, aoi_code="south_c",
        insar_building_id=1, danger_level=0, match_method="pip", match_confidence=1.0,
    ))
    # notify=False (the backfill path): status updates, but no inbox spam.
    coverage = insar_verify_tasks._verify(db, listing_id=p.id, recipient_user_id=None, notify=False)

    assert coverage == VERIFICATION_MONITORED
    assert db.query(Notification).count() == 0


def test_listing_without_address_is_not_monitored(db, monkeypatch):
    u = _user(db)
    p = _listing(db, with_address=False)
    # resolve_and_link must NOT be called when there's no coordinate.
    def _boom(*a, **k):
        raise AssertionError("resolve_and_link should not run without an address")
    monkeypatch.setattr(insar_verify_tasks.insar_resolver, "resolve_and_link", _boom)

    coverage = insar_verify_tasks._verify(db, listing_id=p.id, recipient_user_id=u.id, notify=True)
    assert coverage == VERIFICATION_NOT_MONITORED
    assert db.get(Property, p.id).verification_status == VERIFICATION_NOT_MONITORED


# ---- the Celery wrapper: dedupe lock vs. its own retries --------------------------------------------------
# Found on a real worker (dev/e2e/celery_worker_check.py, M7 §12): the dedupe lock was a bare SETNX taken
# before the work, so when an attempt failed and `autoretry_for` retried it (seconds later, well inside the
# 120 s lock), the retry found its OWN lock and returned "deduped" — a SUCCESS with the listing left
# 'pending' and nobody notified. The same happened to an acks_late redelivery after a lost worker.

class _FakeRedis:
    def __init__(self):
        self.kv = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.kv:
            return None
        self.kv[key] = value
        return True

    def get(self, key):
        return self.kv.get(key)


def _use_redis(monkeypatch, fake):
    """Every Redis the wrapper may use for its lock (the shared client, and celery_helpers' one)."""
    from PE.weespas.services import celery_helpers
    monkeypatch.setattr(celery_helpers, "redis_client", fake)
    monkeypatch.setattr(insar_verify_tasks, "redis_client", fake, raising=False)


class _NullSession:
    def rollback(self):
        pass

    def close(self):
        pass


def test_retry_of_the_same_task_is_not_deduped_by_its_own_lock(monkeypatch):
    fake = _FakeRedis()
    _use_redis(monkeypatch, fake)
    monkeypatch.setattr(insar_verify_tasks, "SessionLocal", _NullSession)
    attempts = []

    def _flaky(db, *, listing_id, recipient_user_id, notify):
        attempts.append(listing_id)
        if len(attempts) == 1:
            raise RuntimeError("transient write failure")
        return VERIFICATION_MONITORED

    monkeypatch.setattr(insar_verify_tasks, "_verify", _flaky)
    # Eager apply runs the real autoretry path: the retry re-executes with the same task id.
    result = insar_verify_tasks.verify_listing.apply(args=["L1", "U1", True], task_id="task-1")

    assert result.get() == VERIFICATION_MONITORED
    assert attempts == ["L1", "L1"]
    assert fake.kv["insar:verify:L1"] == "task-1"


def test_a_different_task_for_the_same_listing_is_still_deduped(monkeypatch):
    fake = _FakeRedis()
    _use_redis(monkeypatch, fake)
    monkeypatch.setattr(insar_verify_tasks, "SessionLocal", _NullSession)
    calls = []
    monkeypatch.setattr(insar_verify_tasks, "_verify",
                        lambda db, **kw: calls.append(kw) or VERIFICATION_NOT_MONITORED)

    first = insar_verify_tasks.verify_listing.apply(args=["L2", "U1", True], task_id="task-a")
    second = insar_verify_tasks.verify_listing.apply(args=["L2", "U1", True], task_id="task-b")
    redelivered = insar_verify_tasks.verify_listing.apply(args=["L2", "U1", True], task_id="task-a")

    assert first.get() == VERIFICATION_NOT_MONITORED
    assert second.get() == "deduped"
    assert redelivered.get() == VERIFICATION_NOT_MONITORED      # same id: a redelivery runs
    assert len(calls) == 2


def test_claim_fails_closed_when_redis_errors(monkeypatch):
    class _Down:
        def set(self, *a, **k):
            raise ConnectionError("redis down")

        get = set

    monkeypatch.setattr(insar_verify_tasks, "redis_client", _Down())
    assert insar_verify_tasks._claim_verification("L3", "task-x") is False
