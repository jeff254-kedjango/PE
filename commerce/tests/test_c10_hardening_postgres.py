"""C10 hardening regression (2026-12-17) — the criteria of the financial-record review that no executed test
established yet, proven on PostgreSQL under the PRODUCTION role model. (The criteria already established elsewhere are
mapped, criterion → test, in docs/commerce/receipts-and-notifications.md §8.)

  3   the same Idempotency-Key TEXT under a DIFFERENT OPERATION TYPE is a separate scope: a payment, a refund, an
      adjustment and a correction that share one key text are four operations, each replaying only its own identical
      request and each refusing its own mismatched reuse;
  6   approval consumption and the financial-record insertion are ONE transaction: a failure after the consumption
      (at the outbox step, at the idempotency row, at COMMIT) rolls everything back and leaves the approval unused;
      the documented retry conditions hold — the retry of a rolled-back request with the SAME key and approval
      succeeds; the documented residual (an identical retry AFTER the approval-required success answers 403
      ``approval-invalid``) writes nothing twice; a concurrent double submission performs once;
  7/8 the fingerprint binding, the financial records and the hash-chain history cannot be rewritten, deleted or
      un-guarded with direct SQL by ANY ordinary runtime role (commerce_app with a verified principal, every purpose
      role, the backup role): no UPDATE / DELETE reaches a row, no trigger can be disabled or dropped, no CHECK
      dropped, no replication-role switch;
  12  no runtime role can create an Owner decision with direct SQL — not with a well-formed row, not presenting the
      Project Owner's own signed assertion (it is bound to the migration presenter), not by registering a key of its
      own; the migration credential without the Owner's signature cannot either.

DISPOSABLE PostgreSQL only (COMMERCE_TEST_PG_URL), provisioned as production (tests/operations_pg_support.py), the real
application served as ``commerce_app``. The financial authority is the TEST-ONLY synthetic Owner decision of
tests/finance_support.py, recorded under a synthetic Owner key registered in this disposable database only. Synthetic
fixtures; cash only; nothing external is contacted. No guard, policy or expected outcome of an existing test is changed.
"""
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from PE.commerce.core import financial_authority as fa
from PE.commerce.core import owner_decisions as OD
from PE.commerce.services import operations, receipt_outbox
from PE.ops.db import assertions as A

from . import owner_decision_support as ODS
from .finance_support import CASH, TEST_AUTHORITY, authority, build, place
from .governance_support import API, auth
from .operations_pg_support import build_database, drop_database, establish, rows, scalar, serving
from .test_financial_authority_postgres import DECISION_SQL, INSERT, _record
from .test_schema_postgis import _PG_URL

pytestmark = pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set")

APPROVAL_AUTHORITY = {"note": "TEST-ONLY: a Manager's cash payment needs an in-app approval — not policy",
                      "manager": {**{k: "allowed" for k in sorted(fa.MANAGER_KEYS)}, CASH: "approval_required"},
                      "delegable": sorted(k for k in fa.PAYMENT_ACTIONS if k != CASH)}


def _say(line: str) -> None:
    print(f"[C10-HARDENING] {line}")


@pytest.fixture(scope="module")
def it():
    db = build_database("c10hard")
    try:
        with serving(db) as make_client:
            db.w = build(make_client(), "ch")
        yield db
    finally:
        drop_database(db)


def _order(client, w, tag):
    return place(client, w, customer=f"ch-{tag}-{uuid.uuid4().hex[:6]}")


def _pay(client, who, shop, order, *, key, amount=None, approval=None):
    headers = {**auth(who), "Idempotency-Key": key}
    if approval:
        headers["X-PE-Approval-Id"] = approval
    return client.post(f"{API}/shops/{shop}/shop-orders/{order['id']}/payments/cash",
                       json={"amount_cents": order["total_cents"] if amount is None else amount}, headers=headers)


def _post(client, who, shop, order, kind, body, *, key):
    return client.post(f"{API}/shops/{shop}/shop-orders/{order['id']}/{kind}", json=body,
                       headers={**auth(who), "Idempotency-Key": key})


def _code(r) -> str:
    detail = r.json().get("detail")
    return detail.get("code") if isinstance(detail, dict) else str(detail)


def _sale(it, order_id) -> tuple:
    """(financial records, receipts, outbox events) of an order — the owner's reading."""
    return (scalar(it, "SELECT count(*) FROM financial_records WHERE shop_order_id = :o", o=order_id),
            scalar(it, "SELECT count(*) FROM shop_receipts WHERE shop_order_id = :o", o=order_id),
            scalar(it, "SELECT count(*) FROM receipt_outbox x JOIN shop_receipts r ON r.id = x.receipt_id "
                       "WHERE r.shop_order_id = :o", o=order_id))


# ============================ 3 — one key text, another operation type: another scope ============================

def test_3_the_same_key_text_under_another_operation_type_is_a_separate_scope(it):
    w = it.w
    manager, shop = w["manager_a"], w["a"]
    k = "c10-optype-" + uuid.uuid4().hex
    refund = {"amount_cents": 100, "reason": "synthetic refund"}
    adjustment = {"amount_cents": 50, "direction": "decrease", "reason": "synthetic adjustment"}
    with serving(it) as make_client, authority():
        client = make_client()
        order = _order(client, w, "optype")
        paid = _pay(client, manager, shop, order, key=k)
        assert paid.status_code == 201 and paid.json()["replayed"] is False, paid.text
        payment_id = paid.json()["record"]["id"]
        correction = {"original_record_id": payment_id, "amount_cents": 0, "direction": "decrease",
                      "reason": "synthetic correction"}
        # the SAME key text for three other operation types on the SAME order by the SAME Manager: each is performed
        # (never a replay of the payment, never refused as a reuse of the payment's key)
        made = {"payment": payment_id}
        for kind, body in (("refunds", refund), ("adjustments", adjustment), ("corrections", correction)):
            r = _post(client, manager, shop, order, kind, body, key=k)
            assert r.status_code == 201 and r.json()["replayed"] is False, (kind, r.status_code, r.text)
            made[kind] = r.json()["record"]["id"]
        assert len(set(made.values())) == 4, made
        # each scope replays ITS OWN identical request …
        again = _pay(client, manager, shop, order, key=k)
        assert again.status_code == 201 and again.json()["replayed"] is True and again.json()["record"]["id"] == payment_id
        for kind, body in (("refunds", refund), ("adjustments", adjustment), ("corrections", correction)):
            r = _post(client, manager, shop, order, kind, body, key=k)
            assert r.status_code == 201 and r.json()["replayed"] is True and r.json()["record"]["id"] == made[kind], kind
        # … and refuses ITS OWN mismatched reuse
        r = _pay(client, manager, shop, order, key=k, amount=order["total_cents"] + 1)
        assert r.status_code == 409 and _code(r) == "idempotency-key-reused", r.text
        for kind, body in (("refunds", {**refund, "amount_cents": 101}),
                           ("adjustments", {**adjustment, "direction": "increase"}),
                           ("corrections", {**correction, "amount_cents": 1})):
            r = _post(client, manager, shop, order, kind, body, key=k)
            assert r.status_code == 409 and _code(r) == "idempotency-key-reused", (kind, r.text)
    stored = rows(it, "SELECT scope, order_id, request_fingerprint FROM idempotency_keys WHERE idem_key = :k "
                      "ORDER BY scope", k=k)
    assert [s for s, _o, _f in stored] == sorted(f"fin-{t}:{manager}:{shop}" for t in
                                                 ("payment", "refund", "adjustment", "correction")), stored
    assert sorted(o for _s, o, _f in stored) == sorted(made.values())             # each key row names its own record
    assert len({f for _s, _o, f in stored}) == 4 and all(len(f) == 64 for _s, _o, f in stored)
    assert _sale(it, order["id"]) == (5, 1, 1)                                    # payment + settlement + 3
    _say("3 one key text under payment / refund / adjustment / correction: 4 scopes, 4 operations; each replays its "
         "own identical request and refuses its own mismatched reuse (409)")


# ===================== 6 — approval consumption + record insertion: atomic; retries; the residual =====================

def _approval(it, approval_id) -> tuple:
    return rows(it, "SELECT state, consumed_at IS NOT NULL FROM permission_approvals WHERE id = :i", i=approval_id)[0]


def _performed(it, approval_id) -> int:
    return scalar(it, "SELECT count(*) FROM permission_decisions WHERE approval_id = :a AND effect = 'performed'",
                  a=approval_id)


def _approved_request(client, it, order, key) -> str:
    w = it.w
    r = _pay(client, w["manager_a"], w["a"], order, key=key)
    assert r.status_code == 403 and _code(r) == "approval-required", r.text
    approval = r.json()["detail"]["approval_id"]
    d = client.post(f"{API}/shops/{w['a']}/approvals/{approval}/decide", json={"decision": "approve"},
                    headers=auth(w["owner"]))
    assert d.status_code == 200, d.text
    assert _approval(it, approval) == ("approved", False)
    return approval


def test_6_a_failure_after_the_consumption_rolls_back_the_record_and_the_approval_and_the_same_retry_succeeds(
        it, monkeypatch):
    w = it.w
    manager, shop = w["manager_a"], w["a"]
    with serving(it) as make_client, authority(APPROVAL_AUTHORITY):
        client = make_client()
        order = _order(client, w, "atomic")
        key = "c10-atomic-" + uuid.uuid4().hex
        approval = _approved_request(client, it, order, key)

        def boom(*_a, **_k):
            raise RuntimeError("synthetic failure after the approval was consumed and the records flushed")

        # the three steps AFTER ``consume_approvals_now`` + the two record inserts (services/financial_records.py):
        # the outbox event, the idempotency row, and COMMIT itself
        real_commit = operations.commit_or_replay
        state = {"flushed": None}

        def failing_commit(db, scope_, key_, fingerprint=None):
            db.flush()                                     # everything of the sale is IN the transaction …
            state["flushed"] = (
                db.execute(text("SELECT count(*) FROM financial_records WHERE shop_order_id = :o"),
                           {"o": order["id"]}).scalar(),
                db.execute(text("SELECT consumed_at IS NOT NULL FROM permission_approvals WHERE id = :i"),
                           {"i": approval}).scalar())
            raise RuntimeError("synthetic failure at COMMIT")   # … and the transaction never commits

        for label, target, name, fake in (("the outbox event", receipt_outbox, "enqueue_shop_receipt", boom),
                                          ("the idempotency row", operations, "remember", boom),
                                          ("COMMIT", operations, "commit_or_replay", failing_commit)):
            monkeypatch.setattr(target, name, fake)
            failed = _pay(client, manager, shop, order, key=key, approval=approval)
            monkeypatch.undo()
            assert failed.status_code == 500, (label, failed.status_code, failed.text)
            assert _sale(it, order["id"]) == (0, 0, 0), label
            assert _approval(it, approval) == ("approved", False), label
            assert _performed(it, approval) == 0, label
            assert scalar(it, "SELECT count(*) FROM idempotency_keys WHERE idem_key = :k", k=key) == 0, label
            _say(f"6 failure at {label}: 500; 0 records, 0 receipts, 0 events, 0 key rows; approval approved + unused")
        # the COMMIT case really had the records written and the approval consumed inside the transaction it lost
        assert state["flushed"] == (2, True), state
        assert operations.commit_or_replay is real_commit

        # documented retry condition: the request that was rolled back is retried UNCHANGED (same key, same approval)
        ok = _pay(client, manager, shop, order, key=key, approval=approval)
        assert ok.status_code == 201 and ok.json()["replayed"] is False, ok.text
        payment_id = ok.json()["record"]["id"]
        assert _sale(it, order["id"]) == (2, 1, 1) and _approval(it, approval) == ("approved", True)
        assert _performed(it, approval) == 1
        _say("6 the rolled-back request retried with the same key and approval: 201, approval consumed once")

        # THE DOCUMENTED RESIDUAL (wp-c10-acceptance-record.md §9): the identical retry AFTER the success — same key,
        # same approval, same body — is answered 403 approval-invalid (the single-use approval is checked before the
        # idempotent replay). Safe: nothing is written twice.
        for _ in range(3):
            again = _pay(client, manager, shop, order, key=key, approval=approval)
            assert again.status_code == 403 and _code(again) == "approval-invalid", again.text
        # the identical retry WITHOUT naming the approval: refused too (a new approval would be needed), nothing written
        bare = _pay(client, manager, shop, order, key=key)
        assert bare.status_code == 403 and _code(bare) == "approval-required", bare.text
        assert _sale(it, order["id"]) == (2, 1, 1)
        assert _approval(it, approval) == ("approved", True) and _performed(it, approval) == 1
        assert rows(it, "SELECT order_id FROM idempotency_keys WHERE idem_key = :k", k=key) == [(payment_id,)]
        assert scalar(it, "SELECT count(*) FROM financial_records WHERE shop_order_id = :o AND record_type = 'payment'",
                      o=order["id"]) == 1
    _say("6 residual: identical retry after the approval-required success → 403 approval-invalid ×3 (and 403 "
         "approval-required without the approval id); still 1 payment, 1 settlement, 1 receipt, 1 event, 1 key row")


def test_6_a_concurrent_double_submission_of_an_approved_request_performs_once(it):
    w = it.w
    manager, shop = w["manager_a"], w["a"]
    n = 6
    with serving(it, pool_size=n + 2) as make_client, authority(APPROVAL_AUTHORITY):
        order = _order(make_client(), w, "appr-conc")
        key = "c10-appr-conc-" + uuid.uuid4().hex
        approval = _approved_request(make_client(), it, order, key)
        out, barrier = [None] * n, threading.Barrier(n)

        def run(i):
            client = make_client()
            barrier.wait(timeout=60)
            out[i] = _pay(client, manager, shop, order, key=key, approval=approval)
        threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
        [t.start() for t in threads]
        [t.join(timeout=180) for t in threads]
    statuses = [r.status_code for r in out]
    performed = [r for r in out if r.status_code == 201 and r.json()["replayed"] is False]
    assert len(performed) == 1, statuses
    # every other submission is either the safe replay of that one payment or refused — never a second write
    for r in out:
        if r is performed[0]:
            continue
        if r.status_code == 201:
            assert r.json()["replayed"] is True and r.json()["record"]["id"] == performed[0].json()["record"]["id"]
        else:
            assert r.status_code == 403 and _code(r) == "approval-invalid", (r.status_code, r.text)
    assert _sale(it, order["id"]) == (2, 1, 1)
    assert _approval(it, approval) == ("approved", True)
    assert scalar(it, "SELECT count(*) FROM idempotency_keys WHERE idem_key = :k", k=key) == 1
    _say(f"6 {n} concurrent submissions of one approved request: statuses {sorted(statuses)}; 1 performed; "
         f"1 payment, 1 settlement, 1 receipt, 1 event; approval consumed once")


# ================== 7 / 8 / 12 — direct SQL as EVERY ordinary runtime role (and what it cannot do) ==================

def _runtime_roles(it) -> list[str]:
    """Every login role of the model that is not the migration credential: commerce_app, the purpose roles, backup."""
    return [r for r in it.model.login_roles if r != it.model.migrator]


def _connect(it, role: str, principal: str | None):
    eng = create_engine(it.url(role))
    conn = eng.connect()
    conn.begin()
    if principal and role == it.role("commerce_app"):       # the tenant key is presented by commerce_app only
        establish(it, conn, principal)
    return eng, conn


def _no_effect(conn, sql: str, **params) -> str:
    """The statement is refused by the database, or reaches no row. Returns how."""
    try:
        with conn.begin_nested():
            n = conn.execute(text(sql), params).rowcount
    except DBAPIError as exc:
        return "refused: " + str(exc.orig).splitlines()[0][:90]
    assert n == 0, f"{sql} affected {n} row(s)"
    return "no row reached"


def _refused(conn, sql: str, **params) -> str:
    with pytest.raises(DBAPIError) as exc:
        with conn.begin_nested():
            conn.execute(text(sql), params)
    return str(exc.value.orig).splitlines()[0][:90]


@pytest.fixture(scope="module")
def paid(it):
    """One completed sale (payment, settlement, receipt, event) and its financial idempotency key."""
    w = it.w
    with serving(it) as make_client, authority():
        client = make_client()
        order = _order(client, w, "direct")
        key = "c10-direct-" + uuid.uuid4().hex
        r = _pay(client, w["manager_a"], w["a"], order, key=key)
        assert r.status_code == 201, r.text
    return {"order": order, "key": key, "payment_id": r.json()["record"]["id"]}


def _financial_state(it, paid) -> tuple:
    return (rows(it, "SELECT id, seq, record_type, amount_cents, effect_cents, actor_user_uuid, actor_role, permission, "
                     "prev_hash, row_hash FROM financial_records WHERE shop_order_id = :o ORDER BY seq",
                 o=paid["order"]["id"]),
            rows(it, "SELECT id, scope, idem_key, order_id, status_code, request_fingerprint FROM idempotency_keys "
                     "WHERE idem_key = :k", k=paid["key"]),
            rows(it, "SELECT id, receipt_hash, chain_tip_hash FROM shop_receipts WHERE shop_order_id = :o",
                 o=paid["order"]["id"]),
            rows(it, "SELECT tgname, tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                     "WHERE NOT t.tgisinternal AND c.relname IN ('financial_records', 'idempotency_keys', "
                     "'owner_decisions', 'shop_receipts') ORDER BY 1"),
            rows(it, "SELECT conname FROM pg_constraint WHERE conname = 'ck_idempotency_financial_fingerprint'"))


def test_7_8_no_runtime_role_can_rewrite_delete_or_unguard_the_fingerprints_records_or_chain_with_direct_sql(it, paid):
    w = it.w
    before = _financial_state(it, paid)
    assert len(before[0]) == 2 and len(before[1]) == 1 and before[4], before
    assert all(enabled == "O" for _n, enabled in before[3]) and len(before[3]) >= 6, before[3]
    key_id = before[1][0][0]
    scope = f"fin-payment:{w['manager_a']}:{w['a']}"
    rewrite = (
        # --- the fingerprint binding (criterion 7)
        ("UPDATE idempotency_keys SET request_fingerprint = :z WHERE id = :i", dict(z="0" * 64, i=key_id)),
        ("UPDATE idempotency_keys SET order_id = 'another-record' WHERE id = :i", dict(i=key_id)),
        ("UPDATE idempotency_keys SET scope = 'm9-something:x:y' WHERE id = :i", dict(i=key_id)),
        ("DELETE FROM idempotency_keys WHERE id = :i", dict(i=key_id)),
        # --- the records and the chain (criterion 8)
        ("UPDATE financial_records SET amount_cents = amount_cents + 1 WHERE id = :p", dict(p=paid["payment_id"])),
        ("UPDATE financial_records SET row_hash = :z, prev_hash = :z WHERE shop_order_id = :o",
         dict(z="0" * 64, o=paid["order"]["id"])),
        ("UPDATE financial_records SET actor_user_uuid = 'somebody-else' WHERE id = :p", dict(p=paid["payment_id"])),
        ("DELETE FROM financial_records WHERE shop_order_id = :o", dict(o=paid["order"]["id"])),
        ("UPDATE shop_receipts SET receipt_hash = :z, chain_tip_hash = :z WHERE shop_order_id = :o",
         dict(z="0" * 64, o=paid["order"]["id"])),
        ("DELETE FROM shop_receipts WHERE shop_order_id = :o", dict(o=paid["order"]["id"])),
    )
    unguard = (
        "TRUNCATE financial_records CASCADE",
        "TRUNCATE idempotency_keys",
        "ALTER TABLE idempotency_keys DISABLE TRIGGER trg_idempotency_keys_financial_guard",
        "ALTER TABLE idempotency_keys DISABLE TRIGGER ALL",
        "DROP TRIGGER trg_idempotency_keys_financial_guard ON idempotency_keys",
        "ALTER TABLE idempotency_keys DROP CONSTRAINT ck_idempotency_financial_fingerprint",
        "ALTER TABLE idempotency_keys ALTER COLUMN request_fingerprint DROP DEFAULT",
        "ALTER TABLE financial_records DISABLE TRIGGER ALL",
        "ALTER TABLE financial_records DISABLE TRIGGER USER",
        "ALTER TABLE financial_records DISABLE ROW LEVEL SECURITY",
        "ALTER TABLE financial_records NO FORCE ROW LEVEL SECURITY",
        "DROP FUNCTION financial_records_guard() CASCADE",
        "CREATE OR REPLACE FUNCTION financial_records_guard() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RETURN NEW; END $$",
        "CREATE OR REPLACE FUNCTION idempotency_keys_financial_guard() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RETURN NEW; END $$",
        "SET session_replication_role = replica",
        "SET LOCAL session_replication_role = replica",
        f"SET ROLE {it.model.owner}",
        f"SET ROLE {it.model.migrator}",
    )
    roles = _runtime_roles(it)
    assert it.role("commerce_app") in roles and it.role("commerce_sweeper") in roles and it.model.backup in roles
    outcomes: dict[str, dict[str, int]] = {}
    for role in roles:
        # commerce_app is tried with the principal of the sale's own writer (the row's most privileged ordinary
        # reader) and with none; the other roles carry no principal (no tenant key is presented by them)
        for principal in ((w["manager_a"], w["owner"], None) if role == it.role("commerce_app") else (None,)):
            eng, conn = _connect(it, role, principal)
            try:
                tally = outcomes.setdefault(role, {"refused": 0, "no row reached": 0})
                for sql, params in rewrite:
                    how = _no_effect(conn, sql, **params)
                    tally["refused" if how.startswith("refused") else "no row reached"] += 1
                for sql in unguard:
                    _refused(conn, sql)
                    tally["refused"] += 1
                # a financial key without (or with a malformed) fingerprint: never accepted from any runtime role
                for fp in (None, "short"):
                    _refused(conn, "INSERT INTO idempotency_keys (id, scope, idem_key, order_id, status_code, "
                                   "request_fingerprint) VALUES (:i, :s, :k, 'x', 201, :f)",
                             i=str(uuid.uuid4()), s=scope, k="c10-direct-raw-" + uuid.uuid4().hex, f=fp)
                    tally["refused"] += 1
            finally:
                conn.rollback(); conn.close(); eng.dispose()
    assert _financial_state(it, paid) == before, "a runtime role changed a financial row, a key, a trigger or a CHECK"
    # the chain still verifies for the application (the receipt's hashes are the chain's)
    with serving(it) as make_client:
        seen = make_client().get(f"{API}/shops/{w['a']}/shop-orders/{paid['order']['id']}/financial",
                                 headers=auth(w["owner"]))
        assert seen.status_code == 200 and seen.json()["chain_verified"] is True, seen.text
    for role, tally in outcomes.items():
        _say(f"7/8 direct SQL as {role}: {tally['refused']} statements refused, {tally['no row reached']} reached no "
             f"row; records, key, receipt, triggers and CHECK unchanged")


def _keys(it) -> list:
    """The registered assertion keys, read by the cluster superuser of the disposable server."""
    eng = create_engine(it.url())
    try:
        with eng.connect() as c:
            return [tuple(r) for r in c.execute(text("SELECT kid, issuer, presenters FROM pe_auth.issuer_key ORDER BY 1"))]
    finally:
        eng.dispose()


def test_12_no_runtime_role_can_create_an_owner_decision_with_direct_sql(it):
    w = it.w
    owner = it.test_owner
    doc = ODS.text_of(TEST_AUTHORITY)
    h = OD.digest(doc)
    before = rows(it, "SELECT id, kind, document_sha256, owner_kid FROM owner_decisions ORDER BY id")
    in_force = rows(it, "SELECT action, manager_outcome, delegable FROM commerce_financial_authority_in_force ORDER BY 1")
    keys_before = _keys(it)
    assert in_force == [], "the module's authority() blocks have all been withdrawn: default deny"
    forged, forged_pem = A.generate_signer("forged-owner-" + uuid.uuid4().hex[:6], A.ISSUER_PROJECT_OWNER)
    statements = (
        (DECISION_SQL, dict(k="financial_authority", d=doc, h=h, o=owner.kid)),
        ("INSERT INTO owner_decisions (kind, document, document_sha256, owner_kid, verified_issuer, verified_subject) "
         "VALUES (:k, :d, :h, :o, 'pe-project-owner', 'the-owner')", dict(k="financial_authority", d=doc, h=h, o=owner.kid)),
        ("UPDATE owner_decisions SET document = :d, document_sha256 = :h", dict(d=doc, h=h)),
        ("DELETE FROM owner_decisions", {}),
        ("TRUNCATE owner_decisions", {}),
        ("ALTER TABLE owner_decisions DISABLE TRIGGER ALL", {}),
        ("DROP TRIGGER trg_owner_decisions_guard ON owner_decisions", {}),
        ("CREATE OR REPLACE FUNCTION owner_decisions_guard() RETURNS trigger LANGUAGE plpgsql AS "
         "$$ BEGIN RETURN NEW; END $$", {}),
        ("CREATE OR REPLACE VIEW commerce_financial_authority_in_force AS SELECT 1 AS decision_id, "
         "'payments.cash.record'::text AS action, 'allowed'::text AS manager_outcome, true AS delegable", {}),
        ("INSERT INTO commerce_financial_authority_in_force (decision_id, action, manager_outcome, delegable) "
         "VALUES (1, 'payments.cash.record', 'allowed', true)", {}),
        # a Project-Owner key of its own
        ("INSERT INTO pe_auth.issuer_key (kid, issuer, audience, purposes, presenters, max_lifetime_s, modulus, "
         "exponent, modulus_bytes, modulus_digits, barrett_mu, spki_sha256) VALUES ('forged', 'pe-project-owner', "
         ":aud, ARRAY['owner_decision'], ARRAY[current_user::text], 300, 3, 65537, 0, 0, 0, 'x')",
         dict(aud=A.AUD_COMMERCE)),
        ("UPDATE pe_auth.issuer_key SET presenters = presenters || current_user::text", {}),
        ("DELETE FROM pe_auth.issuer_key", {}),
    )
    tally: dict[str, int] = {}
    for role in _runtime_roles(it):
        for principal in ((w["owner"], w["manager_a"], None) if role == it.role("commerce_app") else (None,)):
            eng, conn = _connect(it, role, principal)
            try:
                for sql, params in statements:
                    how = _no_effect(conn, sql, **params)
                    assert how.startswith("refused") or sql.startswith(("UPDATE", "DELETE")), (role, sql, how)
                    tally[role] = tally.get(role, 0) + 1
                # registering a key through the library (what provisioning does): refused for a runtime role
                with pytest.raises(DBAPIError):
                    with conn.begin_nested():
                        A.register_key(conn, kid=forged.kid, issuer=A.ISSUER_PROJECT_OWNER, audience=A.AUD_COMMERCE,
                                       public_pem=forged_pem, purposes=[A.PURPOSE_OWNER_DECISION],
                                       presenters=[role], max_lifetime_s=300)
                tally[role] += 1
            finally:
                conn.rollback(); conn.close(); eng.dispose()
        # the Project Owner's OWN signed assertion (the synthetic Owner of this disposable database), presented by a
        # runtime role: the key is registered for the migration presenter only — refused; and a self-signed "Owner"
        # assertion under an unregistered key: refused. Whichever step refuses, no decision is written.
        for signer, label in ((owner, "the Owner's assertion presented by a runtime role"),
                              (None, "a self-made Project-Owner key")):
            eng, conn = _connect(it, role, None)
            try:
                assertion = (owner.sign("financial_authority", doc) if signer is not None else forged.mint(
                    audience=A.AUD_COMMERCE, purpose=A.PURPOSE_OWNER_DECISION, subject="forged-owner",
                    cnf=A.process_presenter().jwk(), extra={"dkd": "financial_authority", "dsh": h, "okid": forged.kid}))
                with pytest.raises(DBAPIError):
                    with conn.begin_nested():
                        A.establish(conn, assertion, A.AUD_COMMERCE)
                        conn.execute(text(DECISION_SQL), dict(k="financial_authority", d=doc, h=h,
                                                              o=owner.kid if signer is not None else forged.kid))
                tally[role] += 1
            finally:
                conn.rollback(); conn.close(); eng.dispose()
    # the migration credential WITHOUT the Owner's signature — and with the forged key's — cannot either
    with it.engine("owner").connect() as c, c.begin():
        _refused(c, DECISION_SQL, k="financial_authority", d=doc, h=h, o=owner.kid)
        with pytest.raises(DBAPIError):
            with c.begin_nested():
                A.establish(c, forged.mint(audience=A.AUD_COMMERCE, purpose=A.PURPOSE_OWNER_DECISION,
                                           subject="forged-owner", cnf=A.process_presenter().jwk(),
                                           extra={"dkd": "financial_authority", "dsh": h, "okid": forged.kid}),
                            A.AUD_COMMERCE)
                c.execute(text(DECISION_SQL), dict(k="financial_authority", d=doc, h=h, o=forged.kid))
        c.rollback()
    assert rows(it, "SELECT id, kind, document_sha256, owner_kid FROM owner_decisions ORDER BY id") == before
    assert rows(it, "SELECT action, manager_outcome, delegable FROM commerce_financial_authority_in_force "
                    "ORDER BY 1") == []
    assert _keys(it) == keys_before
    # and so the write stays refused: a Manager's direct insert of a payment record, no authority in force
    with serving(it) as make_client:
        order = _order(make_client(), w, "still-denied")
        r = _pay(make_client(), w["manager_a"], w["a"], order, key="c10-denied-" + uuid.uuid4().hex)
        assert r.status_code == 403, r.text
    eng, conn = _connect(it, it.role("commerce_app"), w["manager_a"])
    try:
        _refused(conn, INSERT, **_record(conn, it, order, actor=w["manager_a"]))
    finally:
        conn.rollback(); conn.close(); eng.dispose()
    assert _sale(it, order["id"]) == (0, 0, 0)
    for role, n in tally.items():
        _say(f"12 direct SQL as {role}: {n} attempts to create / alter / forge an Owner decision or key — none took "
             f"effect")
