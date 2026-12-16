"""C10 — the three independently reproduced financial defects (2026-12-16), proven on PostgreSQL.

  1A  An Idempotency-Key replayed a previous financial operation when reused for ANOTHER order, amount, currency,
      payment method or correction. Now a financial key stands for one canonical request
      (services/financial_records.py ``request_fingerprint``, stored in ``idempotency_keys.request_fingerprint``,
      mandatory for every "fin-*" scope by CHECK, never re-pointable by trigger) and the key is checked UNDER the order
      lock, so a concurrent identical retry replays and a concurrent mismatched reuse is refused.
  1B  A Manager financial write under ``approval_required`` was refused by the database although valid: the approval
      was consumed at ``before_commit`` while the record was flushed earlier, and ``financial_records_guard`` requires
      the approval consumed in the same transaction BEFORE the record. Now: decision → approval used → record, one
      transaction (services/authorisation.py ``consume_approvals_now``).
  1C  The database let a settlement be attributed to another writer than the payment it settles. Now
      ``financial_records_guard`` requires the settlement's actor, role, permission and delegation to equal the
      payment's — for every writer, the table owner included.

DISPOSABLE PostgreSQL only (COMMERCE_TEST_PG_URL): a database provisioned with the PRODUCTION role model
(tests/operations_pg_support.py), the real application served as ``commerce_app`` with database-verified principals,
direct SQL as ``commerce_app`` and as the migration credential. The financial authority is a SYNTHETIC TEST-ONLY Owner
decision recorded under a synthetic Owner key registered in this disposable database only. Synthetic fixtures; cash
and the inert stub rail; nothing external is contacted.
"""
import threading
import uuid

import pytest
from sqlalchemy import text

from PE.commerce.core import financial_authority as fa
from PE.commerce.services import shop_receipts

from .finance_support import CASH, REFUND, TEST_AUTHORITY, authority, build, delegate, place
from .governance_support import API, auth
from .operations_pg_support import build_database, drop_database, rows, scalar, serving
from .test_financial_authority_postgres import INSERT, RLS, _as, _record, _refused
from .test_schema_postgis import _PG_URL

pytestmark = pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set")

APPROVAL_AUTHORITY = {"note": "TEST-ONLY: a Manager's cash payment needs an in-app approval — not policy",
                      "manager": {**{k: "allowed" for k in sorted(fa.MANAGER_KEYS)}, CASH: "approval_required"},
                      "delegable": sorted(k for k in fa.PAYMENT_ACTIONS if k != CASH)}


def _say(line: str) -> None:
    print(f"[C10-DEFECTS] {line}")


@pytest.fixture(scope="module")
def it():
    db = build_database("c10fix")
    try:
        with serving(db) as make_client:
            client = make_client()
            db.w = build(client, "cx")
            db.make_client = None
        yield db
    finally:
        drop_database(db)


def _orders(client, w, n, tag):
    return [place(client, w, customer=f"cx-{tag}-{i}-{uuid.uuid4().hex[:6]}") for i in range(n)]


def _pay(client, who, shop, order_id, amount, *, method="cash", key, currency=None, approval=None):
    body = {"amount_cents": amount}
    if currency is not None:
        body["currency"] = currency
    headers = {**auth(who), "Idempotency-Key": key}
    if approval:
        headers["X-PE-Approval-Id"] = approval
    return client.post(f"{API}/shops/{shop}/shop-orders/{order_id}/payments/{method}", json=body, headers=headers)


def _post(client, who, shop, order_id, kind, body, *, key):
    return client.post(f"{API}/shops/{shop}/shop-orders/{order_id}/{kind}", json=body,
                       headers={**auth(who), "Idempotency-Key": key})


def _code(r) -> str:
    detail = r.json().get("detail")
    return detail.get("code") if isinstance(detail, dict) else str(detail)


def _records(it, order_id) -> int:
    return scalar(it, "SELECT count(*) FROM financial_records WHERE shop_order_id = :o", o=order_id)


# ===================================== 1A — idempotency bound to the request =====================================

def test_1a_a_reused_key_replays_only_the_identical_payment(it):
    w = it.w
    with serving(it) as make_client, authority():
        client = make_client()
        first, other = _orders(client, w, 2, "pay")
        k = "c10-1a-" + uuid.uuid4().hex
        r = _pay(client, w["manager_a"], w["a"], first["id"], first["total_cents"], key=k)
        assert r.status_code == 201 and r.json()["replayed"] is False, r.text
        record_id = r.json()["record"]["id"]
        # identical request — and its equivalent spellings (currency named, lower-case): REPLAY
        for currency in (None, first["currency"], first["currency"].lower()):
            again = _pay(client, w["manager_a"], w["a"], first["id"], first["total_cents"], key=k, currency=currency)
            assert again.status_code == 201 and again.json()["replayed"] is True, again.text
            assert again.json()["record"]["id"] == record_id
        # the same key for ANOTHER order, amount, currency or method: CONFLICT — nothing written for them
        cases = [("another order", dict(order_id=other["id"], amount=other["total_cents"])),
                 ("another amount", dict(order_id=first["id"], amount=first["total_cents"] + 1)),
                 ("another currency", dict(order_id=first["id"], amount=first["total_cents"], currency="USD")),
                 ("another method", dict(order_id=first["id"], amount=first["total_cents"], method="rail"))]
        for label, case in cases:
            r = _pay(client, w["manager_a"], w["a"], case["order_id"], case["amount"], key=k,
                     method=case.get("method", "cash"), currency=case.get("currency"))
            assert r.status_code == 409 and _code(r) == "idempotency-key-reused", (label, r.status_code, r.text)
            _say(f"1A payment reuse with {label}: 409 idempotency-key-reused")
        assert _records(it, first["id"]) == 2 and _records(it, other["id"]) == 0
        # the other order is still payable under a FRESH key; a request naming another currency is refused (422)
        r = _pay(client, w["manager_a"], w["a"], other["id"], other["total_cents"], key="c10-1a-new-" + uuid.uuid4().hex,
                 currency="USD")
        assert r.status_code == 422 and _code(r) == "currency-mismatch", r.text
    stored = rows(it, "SELECT request_fingerprint FROM idempotency_keys WHERE idem_key = :k", k=k)
    assert len(stored) == 1 and len(stored[0][0]) == 64


def test_1a_a_reused_key_replays_only_the_identical_correction(it):
    w = it.w
    with serving(it) as make_client, authority():
        client = make_client()
        (order,) = _orders(client, w, 1, "corr")
        paid = _pay(client, w["manager_a"], w["a"], order["id"], order["total_cents"], key="c10-p-" + uuid.uuid4().hex)
        assert paid.status_code == 201, paid.text
        payment_id, settlement_id = paid.json()["record"]["id"], paid.json()["settlement"]["id"]
        k = "c10-1a-refund-" + uuid.uuid4().hex
        r = _post(client, w["manager_a"], w["a"], order["id"], "refunds", {"amount_cents": 100, "reason": "synthetic x"},
                  key=k)
        assert r.status_code == 201, r.text
        refund_id = r.json()["record"]["id"]
        same = _post(client, w["manager_a"], w["a"], order["id"], "refunds",
                     {"amount_cents": 100, "reason": "  synthetic   x "}, key=k)          # whitespace-equivalent
        assert same.status_code == 201 and same.json()["replayed"] and same.json()["record"]["id"] == refund_id
        for label, body in (("another amount", {"amount_cents": 200, "reason": "synthetic x"}),
                            ("another reason", {"amount_cents": 100, "reason": "synthetic y"})):
            r = _post(client, w["manager_a"], w["a"], order["id"], "refunds", body, key=k)
            assert r.status_code == 409 and _code(r) == "idempotency-key-reused", (label, r.text)
            _say(f"1A refund reuse with {label}: 409")
        # a correction: another target record, another direction
        k2 = "c10-1a-corr-" + uuid.uuid4().hex
        base = {"original_record_id": payment_id, "amount_cents": 0, "direction": "decrease", "reason": "synthetic fix"}
        assert _post(client, w["manager_a"], w["a"], order["id"], "corrections", base, key=k2).status_code == 201
        for label, body in (("another target", {**base, "original_record_id": settlement_id}),
                            ("another direction", {**base, "direction": "increase"}),
                            ("another amount", {**base, "amount_cents": 1})):
            r = _post(client, w["manager_a"], w["a"], order["id"], "corrections", body, key=k2)
            assert r.status_code == 409 and _code(r) == "idempotency-key-reused", (label, r.text)
            _say(f"1A correction reuse with {label}: 409")
        # an adjustment: another direction
        k3 = "c10-1a-adj-" + uuid.uuid4().hex
        adj = {"amount_cents": 50, "direction": "decrease", "reason": "synthetic adjustment"}
        assert _post(client, w["manager_a"], w["a"], order["id"], "adjustments", adj, key=k3).status_code == 201
        r = _post(client, w["manager_a"], w["a"], order["id"], "adjustments", {**adj, "direction": "increase"}, key=k3)
        assert r.status_code == 409 and _code(r) == "idempotency-key-reused", r.text
    # 2 (payment + settlement) + refund + correction + adjustment
    assert _records(it, order["id"]) == 5 and refund_id != payment_id


def test_1a_a_key_is_scoped_to_its_actor_and_shop(it):
    """The same key text used by ANOTHER Manager (or in another shop) is another key: an independent operation, never
    a replay of somebody else's."""
    w = it.w
    with serving(it) as make_client, authority():
        client = make_client()
        a1, a2 = _orders(client, w, 2, "scope")
        (b1,) = [place(client, w, shop="b", customer="cx-scope-b-" + uuid.uuid4().hex[:6])]
        k = "c10-1a-shared-" + uuid.uuid4().hex
        r1 = _pay(client, w["manager_a"], w["a"], a1["id"], a1["total_cents"], key=k)
        r2 = _pay(client, w["manager"], w["a"], a2["id"], a2["total_cents"], key=k)          # another actor
        r3 = _pay(client, w["manager_b"], w["b"], b1["id"], b1["total_cents"], key=k)        # another shop
        assert [x.status_code for x in (r1, r2, r3)] == [201, 201, 201], [x.text for x in (r1, r2, r3)]
        assert len({x.json()["record"]["id"] for x in (r1, r2, r3)}) == 3
        assert not any(x.json()["replayed"] for x in (r1, r2, r3))
    _say("1A same key text, another actor / another shop: three independent payments")


def _together(n, work):
    results, barrier = [None] * n, threading.Barrier(n)

    def run(i):
        barrier.wait()
        results[i] = work(i)
    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_1a_concurrent_identical_requests_make_one_payment_and_replay(it):
    w = it.w
    with serving(it) as make_client, authority():
        (order,) = _orders(make_client(), w, 1, "conc-same")
        k = "c10-1a-conc-" + uuid.uuid4().hex
        out = _together(6, lambda i: _pay(make_client(), w["manager_a"], w["a"], order["id"], order["total_cents"], key=k))
    assert [r.status_code for r in out] == [201] * 6, [r.text for r in out]
    assert len({r.json()["record"]["id"] for r in out}) == 1
    assert sum(1 for r in out if not r.json()["replayed"]) == 1
    assert _records(it, order["id"]) == 2
    assert scalar(it, "SELECT count(*) FROM shop_receipts WHERE shop_order_id = :o", o=order["id"]) == 1
    assert scalar(it, "SELECT count(*) FROM idempotency_keys WHERE idem_key = :k", k=k) == 1
    _say("1A 6 concurrent identical payments: 6 × 201, 1 performed + 5 replays, 1 payment, 1 receipt")


def test_1a_concurrent_mismatched_reuse_is_refused(it):
    w = it.w
    with serving(it) as make_client, authority():
        o1, o2, o3 = _orders(make_client(), w, 3, "conc-diff")
        # the same key for two DIFFERENT orders at once (no shared lock: the unique (scope, key) decides)
        k = "c10-1a-mis-" + uuid.uuid4().hex
        out = _together(2, lambda i: _pay(make_client(), w["manager_a"], w["a"], (o1, o2)[i]["id"],
                                          (o1, o2)[i]["total_cents"], key=k))
        # the same key for the same order with two DIFFERENT methods at once (the order lock serialises them)
        k2 = "c10-1a-mis2-" + uuid.uuid4().hex
        out2 = _together(2, lambda i: _pay(make_client(), w["manager_a"], w["a"], o3["id"], o3["total_cents"], key=k2,
                                           method=("cash", "rail")[i]))
    for results, label in ((out, "two orders"), (out2, "two methods")):
        codes = sorted(r.status_code for r in results)
        assert codes == [201, 409], (label, [r.text for r in results])
        loser = next(r for r in results if r.status_code == 409)
        assert _code(loser) == "idempotency-key-reused", loser.text
        _say(f"1A concurrent mismatched reuse ({label}): one 201, one 409 idempotency-key-reused")
    assert sorted([_records(it, o1["id"]), _records(it, o2["id"])]) == [0, 2]
    assert _records(it, o3["id"]) == 2


def test_1a_the_database_binds_a_financial_key_to_its_request(it):
    """Direct SQL as the restricted runtime role: a financial key without a request fingerprint is refused (CHECK);
    an existing financial key cannot be re-pointed (trigger) — by commerce_app, nor by the table owner."""
    w = it.w
    scope = f"fin-payment:{w['manager_a']}:{w['a']}"
    c = _as(it, w["manager_a"])
    try:
        _refused(c, "INSERT INTO idempotency_keys (id, scope, idem_key, order_id, status_code) "
                    "VALUES (:i, :s, 'c10-raw', 'x', 201)", "ck_idempotency_financial_fingerprint",
                 i=str(uuid.uuid4()), s=scope)
        _refused(c, "INSERT INTO idempotency_keys (id, scope, idem_key, order_id, status_code, request_fingerprint) "
                    "VALUES (:i, :s, 'c10-raw2', 'x', 201, 'short')", "ck_idempotency_financial_fingerprint",
                 i=str(uuid.uuid4()), s=scope)
    finally:
        c.rollback(); c.close()
    existing = rows(it, "SELECT id FROM idempotency_keys WHERE scope = :s LIMIT 1", s=scope)
    assert existing, "the earlier tests left a financial key of manager_a"
    for column, value in (("request_fingerprint", "0" * 64), ("order_id", "another-record"),
                          ("idem_key", "renamed")):
        c = _as(it, w["manager_a"])                # no UPDATE policy for commerce_app: it reaches no row at all
        try:
            assert c.execute(text(f"UPDATE idempotency_keys SET {column} = :v WHERE id = :i"),
                             {"v": value, "i": existing[0][0]}).rowcount == 0
        finally:
            c.rollback(); c.close()
        with it.engine("owner").connect() as c, c.begin():
            _refused(c, f"UPDATE idempotency_keys SET {column} = :v WHERE id = :i", "stays bound to the request",
                     v=value, i=existing[0][0])
            c.rollback()
    assert rows(it, "SELECT id FROM idempotency_keys WHERE scope = :s LIMIT 1", s=scope) == existing
    _say("1A direct SQL: fin key without/with malformed fingerprint refused (CHECK); commerce_app reaches no row to "
         "update; the table owner's re-pointing refused (trigger)")


def test_1a_a_financial_key_written_before_fingerprints_is_never_replayed():
    """An UPGRADED database: a financial idempotency row written before request fingerprints existed (NULL) cannot be
    verified as the same request — reusing its key is refused (409 idempotency-key-unverifiable), never replayed."""
    from PE.commerce.core.database import create_tables
    from PE.ops.db import privileges as P
    up = build_database("c10leg")
    try:
        with serving(up) as make_client:
            client = make_client()
            w = build(client, "lg")
            (order,) = _orders(client, w, 1, "legacy")
        owner = up.engine("owner")
        with owner.begin() as c:                   # → the previous release's shape: no CHECK, no fingerprint column
            c.execute(text("DROP TRIGGER trg_idempotency_keys_financial_guard ON idempotency_keys"))
            c.execute(text("ALTER TABLE idempotency_keys DROP COLUMN request_fingerprint CASCADE"))
            c.execute(text("INSERT INTO idempotency_keys (id, scope, idem_key, order_id, status_code) "
                           "VALUES (:i, :s, 'legacy-key', :o, 201)"),
                      {"i": str(uuid.uuid4()), "s": f"fin-payment:{w['manager_a']}:{w['a']}", "o": order["id"]})
        for _run in (1, 2):                        # the upgrade path, idempotent
            create_tables(bind=owner, model=up.model)
            with owner.begin() as c:
                P.apply_grants(c, up.model)
        assert rows(up, "SELECT convalidated FROM pg_constraint WHERE conname = 'ck_idempotency_financial_fingerprint'") \
            == [(False,)]
        assert rows(up, "SELECT request_fingerprint FROM idempotency_keys WHERE idem_key = 'legacy-key'") == [(None,)]
        with serving(up) as make_client, authority():
            r = _pay(make_client(), w["manager_a"], w["a"], order["id"], order["total_cents"], key="legacy-key")
        assert r.status_code == 409 and _code(r) == "idempotency-key-unverifiable", r.text
        assert _records(up, order["id"]) == 0
        _say("1A upgraded database: a pre-fingerprint financial key → 409 idempotency-key-unverifiable, nothing written")
    finally:
        drop_database(up)


# ================================ 1B — approval consumed in order, in one transaction ================================

def _approval_state(it, approval_id):
    return rows(it, "SELECT state, consumed_at IS NOT NULL FROM permission_approvals WHERE id = :i", i=approval_id)[0]


def test_1b_a_manager_approval_required_payment_succeeds_and_uses_its_approval_once(it, monkeypatch):
    w = it.w
    with serving(it) as make_client, authority(APPROVAL_AUTHORITY):
        client = make_client()
        o1, o2 = _orders(client, w, 2, "appr")
        r = _pay(client, w["manager_a"], w["a"], o1["id"], o1["total_cents"], key="c10-1b-" + uuid.uuid4().hex)
        assert r.status_code == 403 and _code(r) == "approval-required", r.text
        approval = r.json()["detail"]["approval_id"]
        d = client.post(f"{API}/shops/{w['a']}/approvals/{approval}/decide", json={"decision": "approve"},
                        headers=auth(w["owner"]))
        assert d.status_code == 200, d.text
        assert _approval_state(it, approval) == ("approved", False)

        # a failure AFTER the approval was consumed and the records written (the receipt step): the whole sale rolls
        # back — no record, no receipt, no event — and the approval is NOT used
        def boom(*_a, **_k):
            raise RuntimeError("synthetic failure while issuing the receipt")
        monkeypatch.setattr(shop_receipts, "issue", boom)
        failed = _pay(client, w["manager_a"], w["a"], o1["id"], o1["total_cents"], key="c10-1b-f-" + uuid.uuid4().hex,
                      approval=approval)
        assert failed.status_code == 500
        monkeypatch.undo()
        assert _records(it, o1["id"]) == 0 and _approval_state(it, approval) == ("approved", False)
        assert scalar(it, "SELECT count(*) FROM receipt_outbox o JOIN shop_receipts r ON r.id = o.receipt_id "
                          "WHERE r.shop_order_id = :o", o=o1["id"]) == 0
        _say("1B failure after consumption (receipt step): rolled back, 0 records, approval still unused")

        # the valid approval-required Manager payment: SUCCEEDS (the defect refused it at the database)
        ok = _pay(client, w["manager_a"], w["a"], o1["id"], o1["total_cents"], key="c10-1b-ok-" + uuid.uuid4().hex,
                  approval=approval)
        assert ok.status_code == 201, ok.text
        body = ok.json()
        assert body["record"]["actor_user_uuid"] == w["manager_a"] and body["receipt"]["shop_order_id"] == o1["id"]
        assert _approval_state(it, approval) == ("approved", True)
        assert _records(it, o1["id"]) == 2
        decisions = rows(it, "SELECT count(*) FROM permission_decisions WHERE approval_id = :a AND effect = 'performed'",
                         a=approval)
        assert decisions == [(1,)]
        _say("1B valid Manager approval-required payment: 201, approval consumed once, 1 performed decision")

        # a second use of the same approval: refused (on the same operation with a new key)
        again = _pay(client, w["manager_a"], w["a"], o1["id"], o1["total_cents"], key="c10-1b-2-" + uuid.uuid4().hex,
                     approval=approval)
        assert again.status_code == 403 and _code(again) == "approval-invalid", again.text
        # an approval of one operation never serves another (o2)
        other = _pay(client, w["manager_a"], w["a"], o2["id"], o2["total_cents"], key="c10-1b-3-" + uuid.uuid4().hex,
                     approval=approval)
        assert other.status_code == 403 and _code(other) == "approval-invalid", other.text
        assert _records(it, o2["id"]) == 0
    _say("1B second use and use on another operation: 403 approval-invalid")


def test_1b_the_database_still_refuses_an_approval_required_write_without_a_consumed_approval(it):
    """The guard was NOT weakened: as commerce_app, a Manager whose outcome is approval_required cannot insert the
    record directly — no approval consumed in this transaction."""
    w = it.w
    with serving(it) as make_client, authority(APPROVAL_AUTHORITY):
        (order,) = _orders(make_client(), w, 1, "appr-raw")
        c = _as(it, w["manager_a"])
        try:
            _refused(c, INSERT, (RLS, "does not hold this financial action"),
                     **_record(c, it, order, actor=w["manager_a"]))
        finally:
            c.rollback(); c.close()
    _say("1B direct SQL without a consumed approval: refused")


# =================================== 1C — the settlement is the payment's writer ===================================

def _payment_then(it, order, payer, *, role="manager", delegation=None):
    """A payment written by ``payer`` (direct SQL, its own verified principal), committed; returns its row dict."""
    c = _as(it, payer)
    try:
        payment = _record(c, it, order, actor=payer, role=role, delegation_id=delegation)
        c.execute(text(INSERT), payment)
        c.commit()
    finally:
        c.close()
    return payment


def _settlement_row(c, it, order, payment, **over):
    values = dict(record_type="settlement", method=None, original_record_id=payment["id"],
                  payment_record_id=payment["id"], effect_cents=0, commission_cents=0,
                  net_to_shop_cents=order["total_cents"], commission_status="not_assessed", state_after="settled",
                  role=payment["actor_role"], delegation_id=payment["delegation_id"], permission=payment["permission"])
    actor = over.pop("actor", payment["actor_user_uuid"])
    values.update(over)
    return _record(c, it, order, actor=actor, **values)


def test_1c_the_database_requires_the_settlement_writer_to_be_the_payment_writer(it):
    w = it.w
    with serving(it) as make_client, authority():
        client = make_client()
        orders = _orders(client, w, 3, "attr")
        g1 = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH]).json()["id"]
        g2 = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH, REFUND]).json()["id"]
        # ---- a Manager's payment
        payment = _payment_then(it, orders[0], w["manager_a"])
        # another authorised Manager of the shop settles it: REFUSED (the defect accepted it)
        c = _as(it, w["manager"])
        try:
            _refused(c, INSERT, "attributed to the writer of the payment",
                     **_settlement_row(c, it, orders[0], payment, actor=w["manager"]))
        finally:
            c.rollback(); c.close()
        # whoever writes (the table owner): the same refusals, for another Manager, a Staff role, another permission
        with it.engine("owner").connect() as c, c.begin():
            for label, over in (("another Manager", dict(actor=w["manager"])),
                                ("another role", dict(role="staff", delegation_id=g1, actor=w["cashier"])),
                                ("another permission", dict(permission="payments.payment.take"))):
                _refused(c, INSERT, ("attributed to the writer of the payment", "the permission is the one",
                                     "ck_financial_records_actor"),
                         **_settlement_row(c, it, orders[0], payment, **over))
                _say(f"1C settlement by {label}: refused")
            c.rollback()
        # invalid and missing attribution: refused by the column constraints, whoever writes
        with it.engine("owner").connect() as c, c.begin():
            # (the row guard fires before the CHECK: either refusal is the database's)
            _refused(c, INSERT, ("ck_financial_records_actor", "attributed to the writer of the payment"),
                     **_settlement_row(c, it, orders[0], payment, role="owner"))
            # an invalid role on a record with no payment to compare against: the CHECK itself
            (fresh,) = [o for o in orders[2:3]]
            _refused(c, INSERT, "ck_financial_records_actor",
                     **_record(c, it, fresh, actor=w["manager_a"], role="owner"))
            missing = ("null value", "not-null", "attributed to the writer of the payment")
            _refused(c, INSERT, missing, **{**_settlement_row(c, it, orders[0], payment), "actor_user_uuid": None})
            _refused(c, INSERT, missing, **{**_settlement_row(c, it, orders[0], payment), "actor_role": None})
            # missing attribution on a record with no payment to compare against: refused (the hashed content cannot
            # include a missing actor), and the columns themselves are NOT NULL (catalogue, below)
            _refused(c, INSERT, ("null value", "row_hash is not the hash"),
                     **{**_record(c, it, fresh, actor=w["manager_a"]), "actor_user_uuid": None})
            nullable = dict(c.execute(text(
                "SELECT column_name, is_nullable FROM information_schema.columns WHERE table_name = 'financial_records' "
                "AND column_name IN ('actor_user_uuid', 'actor_role', 'permission')")).all())
            assert nullable == {"actor_user_uuid": "NO", "actor_role": "NO", "permission": "NO"}, nullable
            c.rollback()
        _say("1C invalid role / missing actor / missing role: refused")
        # the correct settlement by the payment's own writer: ACCEPTED
        c = _as(it, w["manager_a"])
        try:
            c.execute(text(INSERT), _settlement_row(c, it, orders[0], payment))
            c.commit()
        finally:
            c.close()
        assert _records(it, orders[0]["id"]) == 2
        _say("1C settlement by the payment's own Manager: accepted")

        # ---- a Staff member's payment under delegation g1; a settlement under ANOTHER grant g2 of the same person
        staff_payment = _payment_then(it, orders[1], w["cashier"], role="staff", delegation=g1)
        c = _as(it, w["cashier"])
        try:
            _refused(c, INSERT, ("attributed to the writer of the payment",),
                     **_settlement_row(c, it, orders[1], staff_payment, delegation_id=g2))
            c.execute(text(INSERT), _settlement_row(c, it, orders[1], staff_payment))      # the same grant: accepted
            c.commit()
        finally:
            c.close()
        _say("1C Staff settlement under another delegation: refused; under the payment's delegation: accepted")
        # ---- through the API the service writes payment and settlement as one writer: still works
        r = _pay(client, w["cashier"], w["a"], orders[2]["id"], orders[2]["total_cents"], key="c10-1c-" + uuid.uuid4().hex)
        assert r.status_code == 201, r.text
        assert r.json()["settlement"]["delegation_id"] == r.json()["record"]["delegation_id"]
    pairs = rows(it, "SELECT count(*) FROM financial_records s JOIN financial_records p ON p.id = s.payment_record_id "
                     "WHERE s.record_type = 'settlement' AND (s.actor_user_uuid <> p.actor_user_uuid "
                     "OR s.actor_role <> p.actor_role OR s.permission <> p.permission "
                     "OR s.delegation_id IS DISTINCT FROM p.delegation_id)")
    assert pairs == [(0,)]


def test_the_earlier_c10_protections_still_hold(it):
    """Spot checks that the corrections weakened nothing: no authority → refused; append-only; Owner writes none."""
    w = it.w
    with serving(it) as make_client:
        (order,) = _orders(make_client(), w, 1, "still")
    c = _as(it, w["manager_a"])
    try:
        _refused(c, INSERT, (RLS, "does not hold this financial action"), **_record(c, it, order, actor=w["manager_a"]))
        _refused(c, "UPDATE financial_records SET reason = 'x'", ("permission denied", "append-only"))
    finally:
        c.rollback(); c.close()
    c = _as(it, w["owner"])
    try:
        _refused(c, INSERT, (RLS, "the Owner reads the financial records"), **_record(c, it, order, actor=w["owner"]))
    finally:
        c.rollback(); c.close()
    assert TEST_AUTHORITY["note"].startswith("TEST-ONLY")
