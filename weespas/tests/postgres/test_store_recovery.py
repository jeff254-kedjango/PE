"""The shared store losing data can never re-authorise a revoked session (real PG + real Redis).

Scenario A  complete data loss (FLUSHALL)                  → fail closed, rebuilt from the database
Scenario B  Redis restarts (empty)                           → same
Scenario C  restored from a STALE snapshot that still says "active" for a since-revoked session
            → its checkpoint is already expired; the worker detects the regression (lower write
              seq, or an older incarnation) and replays before vouching for the store again
Scenario D  the store comes back while revocations are still pending → drained AND verified
Scenario E  data lost after events were already marked published   → replayed from retention
Plus: two workers recovering at once; data lost DURING a recovery; TTLs of tombstones, epoch
keys and active markers against the token lifetimes they protect.

`downstream_accepts` is exactly commerce's / InSAR's decision (their own suites test their
code against a real Redis too; dev/e2e/downstream_revocation_e2e.py runs all three services).
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from PE.weespas.core.config import settings
from PE.weespas.models.auth_session import AuthSession
from PE.weespas.models.revocation_outbox import AuthStoreState, RevocationEvent
from PE.weespas.services import revocation_outbox as outbox
from PE.weespas.services import session_service
from PE.weespas.services.auth_service import revoke_all_tokens
from PE.weespas.models.user import User
from tests.auth_helpers import make_user
from tests.postgres.conftest import downstream_accepts, reconnect


def _verify(SM, worker="w"):
    with SM() as db:
        return outbox.verify_and_checkpoint(db, worker_id=worker)


def _drain(SM):
    with SM() as db:
        db.query(RevocationEvent).filter(RevocationEvent.published_at.is_(None)).update(
            {RevocationEvent.next_attempt_at: datetime.now(timezone.utc), RevocationEvent.locked_until: None})
        db.commit()
        return outbox.drain_once(db, "w")


@pytest.fixture
def world(pg, store):
    """Account with an active device A and a device B revoked AND published."""
    _, _, SM = pg
    with SM() as db:
        uid = make_user(db).id
        a = session_service.create_session(db, uid).id
        b = session_service.create_session(db, uid).id
    assert _verify(SM).status in ("verified", "recovered")
    with SM() as db:
        assert session_service.revoke(db, uid, b).propagation == "complete"
    assert _verify(SM).status == "verified"
    c = store.client()
    assert downstream_accepts(c, uid, a) == "accept" and downstream_accepts(c, uid, b) == "refuse"
    return dict(SM=SM, uid=uid, a=a, b=b, store=store)


def _recovers(world, *, from_status=("recovered",)):
    chk = _verify(world["SM"])
    assert chk.status in from_status, chk
    c = world["store"].client()
    assert c.get("pe:auth_store:checkpoint") == "ok"
    assert downstream_accepts(c, world["uid"], world["b"]) == "refuse"      # B still revoked
    return c


def test_A_full_flush_fails_closed_then_rebuilds(world):
    c = world["store"].client()
    c.flushall()
    assert downstream_accepts(c, world["uid"], world["b"]) == "unavailable"
    assert downstream_accepts(c, world["uid"], world["a"]) == "unavailable"   # nobody, until rebuilt
    c = _recovers(world)
    assert c.get(f"pe:auth_session:{world['b']}") == "revoked"               # tombstone replayed
    # A's marker is gone with the flush: A is refused until its next mint re-marks it.
    assert downstream_accepts(c, world["uid"], world["a"]) == "refuse"
    assert session_service.publish_active(world["a"]) is True
    assert downstream_accepts(c, world["uid"], world["a"]) == "accept"
    with world["SM"]() as db:
        st = db.get(AuthStoreState, 1)
        assert st.last_recovery_events >= 1 and "incarnation" in st.last_recovery_reason


def test_B_restart_empty(world, monkeypatch):
    world["store"].restart()
    reconnect(monkeypatch, world["store"])
    assert downstream_accepts(world["store"].client(), world["uid"], world["b"]) == "unavailable"
    _recovers(world)


def test_C_stale_snapshot_with_an_active_marker_for_a_revoked_session(pg, store, monkeypatch):
    """Snapshot while D is active → revoke D (published) → restore the snapshot."""
    _, _, SM = pg
    monkeypatch.setattr(settings, "auth_store_checkpoint_ttl_s", 2)
    with SM() as db:
        uid = make_user(db).id
        d = session_service.create_session(db, uid).id
    assert _verify(SM).status in ("verified", "recovered")
    store.snapshot("stale.rdb")                                   # D "active", checkpoint 2 s
    with SM() as db:
        assert session_service.revoke(db, uid, d).propagation == "complete"
    _verify(SM)
    time.sleep(2.2)
    store.restart(from_snapshot="stale.rdb")
    reconnect(monkeypatch, store)
    c = store.client()
    assert c.get(f"pe:auth_session:{d}") == "active"              # the stale marker is back
    assert downstream_accepts(c, uid, d) == "unavailable"         # its checkpoint is not
    chk = _verify(SM)
    assert chk.status == "recovered"                              # regression detected, replayed
    assert c.get(f"pe:auth_session:{d}") == "revoked"
    assert downstream_accepts(c, uid, d) == "refuse"


def test_C_a_young_stale_snapshot_is_caught_by_the_write_sequence(pg, store, monkeypatch):
    """Even if the restored snapshot's checkpoint has NOT expired yet, the worker's next
    cycle sees the store's write seq below what the database acknowledged and withdraws it."""
    _, _, SM = pg
    with SM() as db:
        uid = make_user(db).id
        d = session_service.create_session(db, uid).id
    assert _verify(SM).status in ("verified", "recovered")
    store.snapshot("young.rdb")
    with SM() as db:
        assert session_service.revoke(db, uid, d).propagation == "complete"
    store.restart(from_snapshot="young.rdb")
    reconnect(monkeypatch, store)
    c = store.client()
    assert c.get("pe:auth_store:checkpoint") == "ok"              # restored and still in its TTL
    assert c.get(f"pe:auth_session:{d}") == "active"              # the exposure window, bounded:
    chk = _verify(SM)                                             # one worker cycle closes it
    assert chk.status == "recovered"
    assert downstream_accepts(c, uid, d) == "refuse"


def test_C_a_snapshot_from_an_older_incarnation_is_rejected(world, monkeypatch):
    store = world["store"]
    store.snapshot("old-incarnation.rdb")
    store.client().flushall()
    _recovers(world)                                              # incarnation 2
    store.restart(from_snapshot="old-incarnation.rdb")            # incarnation 1 is back
    reconnect(monkeypatch, store)
    with world["SM"]() as db:
        trusted = db.get(AuthStoreState, 1).incarnation
    assert store.client().get("pe:auth_store:incarnation") != trusted
    _recovers(world)


def test_D_store_returns_while_revocations_are_pending(world, monkeypatch):
    store, SM, uid = world["store"], world["SM"], world["uid"]
    with SM() as db:
        sids = [session_service.create_session(db, uid).id for _ in range(5)]
    store.stop()
    for sid in sids:
        with SM() as db:
            assert session_service.revoke(db, uid, sid).propagation == "pending"
    store.start()                                                 # back, empty
    reconnect(monkeypatch, store)
    assert _drain(SM).published == 5
    c = _recovers(world)
    assert all(downstream_accepts(c, uid, s) == "refuse" for s in sids)
    with SM() as db:
        assert db.query(RevocationEvent).filter(RevocationEvent.published_at.is_(None)).count() == 0


def test_E_loss_after_publication_and_account_epochs_too(world):
    """Events already marked published, then the store loses everything: replayed — the
    account-wide epoch as well as the session tombstone."""
    SM, uid = world["SM"], world["uid"]
    with SM() as db:
        revoke_all_tokens(db, db.get(User, uid))
        db.commit()
        assert outbox.publish_now(db, outbox.pending_epoch_events(db, uid)) == "complete"
    c = world["store"].client()
    assert c.get(f"pe:auth_epoch:{uid}") == "1"
    c.flushall()
    c = _recovers(world)
    assert c.get(f"pe:auth_epoch:{uid}") == "1"
    assert downstream_accepts(c, uid, world["a"], ae=0) == "refuse"   # old-epoch token: refused


def test_two_workers_recovering_at_once_agree(world):
    world["store"].client().flushall()
    barrier = threading.Barrier(2, timeout=60)

    def go(n):
        with world["SM"]() as db:
            barrier.wait()
            return outbox.verify_and_checkpoint(db, worker_id=f"w{n}").status

    with ThreadPoolExecutor(2) as pool:
        statuses = sorted(pool.map(go, range(2)))
    assert "recovered" in statuses
    assert set(statuses) <= {"recovered", "recovering_elsewhere", "verified"}
    _recovers(world, from_status=("verified",))                   # one stable incarnation now


def test_data_lost_during_a_recovery_is_not_vouched_for(world, monkeypatch):
    world["store"].client().flushall()
    real = outbox.retained_events

    def flush_mid_recovery(db):
        events = real(db)
        world["store"].client().flushall()                         # wipes the new incarnation
        return events

    monkeypatch.setattr(outbox, "retained_events", flush_mid_recovery)
    chk = _verify(world["SM"])
    assert chk.status == "unverified" and not chk.checkpoint
    assert downstream_accepts(world["store"].client(), world["uid"], world["b"]) == "unavailable"
    monkeypatch.setattr(outbox, "retained_events", real)
    _recovers(world)


def test_ttls_cover_every_credential_they_protect(world):
    """Tombstone and epoch key outlive the longest downstream token minted before the
    revocation; an active marker outlives a token minted now; the checkpoint is short."""
    c = world["store"].client()
    longest_token_s = max(settings.commerce_token_ttl_min, settings.insar_telemetry_token_ttl_min,
                          settings.access_token_expire_minutes) * 60
    assert c.pttl(f"pe:auth_session:{world['b']}") / 1000 > longest_token_s
    assert c.ttl(f"pe:auth_session:{world['a']}") > longest_token_s         # active marker
    assert 0 < c.pttl("pe:auth_store:checkpoint") <= settings.auth_store_checkpoint_ttl_s * 1000
    # A replay never EXTENDS a tombstone: its expiry is anchored to the revocation time.
    before = c.pttl(f"pe:auth_session:{world['b']}")
    c.flushall()
    _recovers(world)
    assert c.pttl(f"pe:auth_session:{world['b']}") <= before
    # And a tombstone that has already run out (older than retention) only leaves the key
    # MISSING — which refuses; it never becomes "active".
    with world["SM"]() as db:
        db.query(RevocationEvent).filter(RevocationEvent.sid == world["b"]).update(
            {RevocationEvent.created_at: datetime.now(timezone.utc) - timedelta(seconds=outbox.retention_seconds() + 5)})
        db.commit()
        ev = db.query(RevocationEvent).filter(RevocationEvent.sid == world["b"]).one()
        outbox.apply_to_store(c, ev)
    assert c.get(f"pe:auth_session:{world['b']}") is None
    assert downstream_accepts(c, world["uid"], world["b"]) == "refuse"


def test_cleanup_never_removes_pending_or_retained_events(world):
    SM = world["SM"]
    old = datetime.now(timezone.utc) - timedelta(seconds=outbox.retention_seconds() + 7200)
    with SM() as db:
        db.add_all([
            RevocationEvent(kind="session_revoked", user_id=world["uid"], sid="old-published",
                            created_at=old, next_attempt_at=old, published_at=old, attempts=1),
            RevocationEvent(kind="session_revoked", user_id=world["uid"], sid="old-pending",
                            created_at=old, next_attempt_at=old, attempts=9),
        ])
        db.commit()
        assert outbox.cleanup(db) == 1
        left = {e.sid for e in db.query(RevocationEvent).all()}
    assert "old-pending" in left and "old-published" not in left and world["b"] in left
