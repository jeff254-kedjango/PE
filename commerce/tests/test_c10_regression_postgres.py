"""C10 regression — the one path of defect 1A that tests/test_c10_defects_postgres.py reaches only by chance: the
UNIQUE-VIOLATION path of a concurrent conflicting key reuse, forced deterministically.

Two Managers' requests can carry the same Idempotency-Key for DIFFERENT orders of one shop. They take different order
locks, so nothing serialises them: both pass the key check (``operations.replayed`` finds nothing), both write, and the
unique (scope, key) of ``idempotency_keys`` decides at COMMIT. The loser's commit raises IntegrityError;
``operations.commit_or_replay`` rolls back EVERYTHING of its transaction (payment, settlement, receipt, outbox event) and
looks the key up again — and, the stored fingerprint being another request's, refuses it (409 idempotency-key-reused)
instead of replaying somebody else's payment. test_c10_defects_postgres.test_1a_concurrent_mismatched_reuse_is_refused
releases two threads at once: which of the two branches (the pre-check, or the unique violation) refuses the loser
depends on timing. Here the first request is HELD between its key check and its commit until the second has
committed, so the refusal can only come from the unique violation — and the test proves that branch ran.

(The identical-request variant cannot reach the unique violation: identical payment requests name the same order, and
the order lock serialises them — the second meets the committed key in the pre-check and replays; that path is
test_c10_defects_postgres.test_1a_concurrent_identical_requests_make_one_payment_and_replay.)

DISPOSABLE PostgreSQL only (COMMERCE_TEST_PG_URL), provisioned with the PRODUCTION role model (tests/operations_pg_support.py),
the real application served as ``commerce_app``; the financial authority is the TEST-ONLY synthetic Owner decision of
tests/finance_support.py. Synthetic fixtures only.
"""
import threading
import uuid

import pytest

from PE.commerce.services import operations

from .finance_support import authority, build, place
from .governance_support import API, auth
from .operations_pg_support import build_database, drop_database, scalar, serving
from .test_schema_postgis import _PG_URL

pytestmark = pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set")


@pytest.fixture(scope="module")
def it():
    db = build_database("c10reg")
    try:
        with serving(db) as make_client:
            db.w = build(make_client(), "cr")
        yield db
    finally:
        drop_database(db)


def _pay(client, who, shop, order, key):
    return client.post(f"{API}/shops/{shop}/shop-orders/{order['id']}/payments/cash",
                       json={"amount_cents": order["total_cents"]}, headers={**auth(who), "Idempotency-Key": key})


def _written(it, order_id) -> tuple:
    return (scalar(it, "SELECT count(*) FROM financial_records WHERE shop_order_id = :o", o=order_id),
            scalar(it, "SELECT count(*) FROM shop_receipts WHERE shop_order_id = :o", o=order_id),
            scalar(it, "SELECT count(*) FROM receipt_outbox x JOIN shop_receipts r ON r.id = x.receipt_id "
                       "WHERE r.shop_order_id = :o", o=order_id))


def test_1a_a_conflicting_reuse_refused_on_the_unique_violation_rolls_the_whole_sale_back(it, monkeypatch):
    w = it.w
    real_commit, real_replayed = operations.commit_or_replay, operations.replayed
    held, release = threading.Event(), threading.Event()
    state = {"commits": 0, "lookups_after_integrity_error": [], "local": threading.local()}
    lock = threading.Lock()

    def gated_commit(db, scope_, key, fingerprint=None):
        with lock:
            state["commits"] += 1
            first = state["commits"] == 1
        if first:                                     # the first request: key checked, sale written — HOLD it here
            held.set()
            assert release.wait(120), "the second request never committed"
        state["local"].inside = True
        try:
            return real_commit(db, scope_, key, fingerprint)
        finally:
            state["local"].inside = False

    def spied_replayed(db, scope_, key, fingerprint=None):
        # commit_or_replay calls replayed() ONLY after its commit raised IntegrityError (operations.py)
        if getattr(state["local"], "inside", False):
            try:
                result = real_replayed(db, scope_, key, fingerprint)
            except Exception as exc:                  # noqa: BLE001 - recorded, then re-raised
                state["lookups_after_integrity_error"].append(getattr(exc, "code", None) or type(exc).__name__)
                raise
            state["lookups_after_integrity_error"].append(("replay", result))
            return result
        return real_replayed(db, scope_, key, fingerprint)

    key = "c10-reg-unique-" + uuid.uuid4().hex
    with serving(it) as make_client, authority():
        o1 = place(make_client(), w, customer="cr-u1-" + uuid.uuid4().hex[:6])
        o2 = place(make_client(), w, customer="cr-u2-" + uuid.uuid4().hex[:6])
        # gate the commit only now (checkout commits through commit_or_replay too)
        monkeypatch.setattr(operations, "commit_or_replay", gated_commit)
        monkeypatch.setattr(operations, "replayed", spied_replayed)
        out: dict = {}
        first = threading.Thread(target=lambda: out.__setitem__("first", _pay(make_client(), w["manager_a"], w["a"],
                                                                                o1, key)))
        first.start()
        assert held.wait(120), "the first request never reached its commit"
        # the first request has passed its key check and written its sale, uncommitted: the second — the same Manager
        # and shop (the key's scope), ANOTHER order (another lock), the SAME key — passes the check too and commits first
        second = threading.Thread(target=lambda: out.__setitem__("second", _pay(make_client(), w["manager_a"], w["a"],
                                                                                  o2, key)))
        second.start()
        second.join(timeout=120)
        assert not second.is_alive(), "the second request blocked behind the held first one"
        release.set()
        first.join(timeout=120)
        assert not first.is_alive()
    assert out["second"].status_code == 201 and out["second"].json()["replayed"] is False, out["second"].text
    assert out["first"].status_code == 409, out["first"].text
    detail = out["first"].json()["detail"]
    assert (detail.get("code") if isinstance(detail, dict) else detail) == "idempotency-key-reused", detail
    # the refusal came from the UNIQUE VIOLATION branch: replayed() ran inside commit_or_replay after IntegrityError
    assert state["lookups_after_integrity_error"] == ["idempotency-key-reused"], state["lookups_after_integrity_error"]
    # … and the loser's whole sale rolled back: no record, no receipt, no outbox event; the winner has one of each
    assert _written(it, o1["id"]) == (0, 0, 0) and _written(it, o2["id"]) == (2, 1, 1)
    assert scalar(it, "SELECT count(*) FROM idempotency_keys WHERE idem_key = :k", k=key) == 1
