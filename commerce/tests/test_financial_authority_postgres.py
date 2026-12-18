"""WP-C10 round 2 (2026-12-15) — ONE financial authority, enforced by PostgreSQL exactly as by the application.

The defect (e2b7e03): the application decided Manager financial authority from an in-memory document whose only
"approval" was a non-empty text, while PostgreSQL's ``pe_writer_insert`` / ``pe_manager_insert`` admitted ANY Manager
in scope — a holder of the runtime credential could record payments and grant delegations no Owner had approved.

Now: the authority is an Owner decision in ``owner_decisions`` recorded only under the Project Owner's
database-verified assertion; ``commerce_financial_authority_in_force`` is its one reading, used by the row policies,
the row guards and the application (core/financial_authority.py ``current``).

Every case below runs DIRECT SQL on a DISPOSABLE PostgreSQL database provisioned as production
(tests/operations_pg_support.py: owner / migrator / commerce_app / purpose roles, no test-harness policy), as the REAL
restricted roles — ``commerce_app`` with a database-verified principal, the migration credential (SET ROLE owner) —
never through the application's checks. The positive paths use a SYNTHETIC Project-Owner key registered in this
disposable database only (tests/owner_decision_support.py): it is not, and cannot become, production policy.
Synthetic fixtures; cash and a fake rail only; nothing external is contacted.
"""
import json
import os
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core import financial_authority as fa
from PE.commerce.core import owner_decisions as OD
from PE.commerce.models.finance import FinancialRecord
from PE.commerce.services import financial_records
from PE.ops.db import assertions as A

from . import owner_decision_support as ODS
from .finance_support import (
    CASH, RAIL, REFUND, REVERSAL, TEST_AUTHORITY, WITHDRAWN, authority, build, decide, delegate, place, revoke,
)
from .operations_pg_support import build_database, drop_database, establish, rows, scalar, serving
from .test_schema_postgis import _PG_URL

pytestmark = pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set")

RLS = "row-level security"
GRANT = fa.GRANT
NARROW = {"note": "TEST-ONLY narrow authority — not policy",
          "manager": {CASH: "allowed", REFUND: "allowed", GRANT: "allowed"}, "delegable": [CASH]}
COLUMNS = ["id", "business_id", "shop_id", "shop_order_id", "seq", "record_type", "method", "original_record_id",
           "payment_record_id", "amount_cents", "effect_cents", "currency", "commission_cents", "net_to_shop_cents",
           "commission_status", "rail_ref", "reason", "actor_user_uuid", "actor_role", "permission", "delegation_id",
           "correlation_id", "state_before", "state_after", "classification", "prev_hash", "row_hash"]
INSERT = (f"INSERT INTO financial_records ({', '.join(COLUMNS)}) VALUES ({', '.join(':' + c for c in COLUMNS)})")
GRANT_SQL = ("INSERT INTO financial_delegations (id, business_id, shop_id, granted_by, granter_membership_id, "
             "staff_user_uuid, staff_membership_id, actions, starts_at, expires_at, reason) VALUES (:id, :b, :s, :g, "
             ":gm, :st, :sm, :a, now(), now() + interval '1 hour', 'synthetic direct grant')")
DECISION_SQL = ("INSERT INTO owner_decisions (kind, document, document_sha256, owner_kid) "
                "VALUES (:k, :d, :h, :o)")


def _say(line: str) -> None:
    print(f"[C10-AUTH] {line}")


@pytest.fixture(scope="module")
def it():
    db = build_database("c10auth")
    try:
        with serving(db) as make_client:
            client = make_client()
            w = build(client, "au")
            w2 = build(client, "av")                      # a SECOND business
            db.w, db.w2 = w, w2
            db.orders = [place(client, w, customer=f"au-buyer-{i}") for i in range(10)]
            db.order_b = place(client, w, shop="b", customer="au-buyer-b")
            db.order_2 = place(client, w2, customer="av-buyer")
            # delegations to use later: created under a TEST-ONLY authority, which is then WITHDRAWN
            with authority():
                db.grant = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH, REFUND]).json()
                db.short = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH], seconds=2).json()
                db.revoked = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH]).json()
                revoke(client, w["owner"], w["a"], db.revoked["id"])
        db.members = {(r[0], r[2]): r[1] for r in rows(
            db, "SELECT user_uuid, id, business_id FROM memberships WHERE revoked_at IS NULL")}
        # decisions of this module's SYNTHETIC Project Owner, recorded through the migration credential
        previous, ODS.RECORDER = ODS.RECORDER, ODS.pg_recorder(db.engine("owner"), db.test_owner)
        try:
            yield db
        finally:
            ODS.RECORDER = previous
    finally:
        drop_database(db)


def _in_force(it) -> list:
    return rows(it, "SELECT action, manager_outcome, delegable FROM commerce_financial_authority_in_force ORDER BY 1")


def _refused(conn, sql: str, words, **params) -> str:
    words = (words,) if isinstance(words, str) else tuple(words)
    with pytest.raises(DBAPIError) as exc:
        with conn.begin_nested():
            conn.execute(text(sql), params)
    message = str(exc.value.orig).splitlines()[0]
    assert any(w in str(exc.value) for w in words), f"{sql[:60]}… → {exc.value}"
    return message


def _accepted(conn, sql: str, **params) -> None:
    with conn.begin_nested():
        conn.execute(text(sql), params)


def _chain_tail(conn, order_id):
    last = conn.execute(text("SELECT seq, row_hash, state_after FROM financial_records WHERE shop_order_id = :o "
                             "ORDER BY seq DESC LIMIT 1"), {"o": order_id}).first()
    return (last[0] + 1, last[1], last[2]) if last else (0, None, "none")


def _record(conn, it, order, *, actor, role="manager", shop=None, business=None, **over) -> dict:
    """A complete, correctly hashed financial_records row continuing ``order``'s chain as ``conn`` sees it."""
    seq, prev, before = _chain_tail(conn, order["id"])
    values = {"id": str(uuid.uuid4()), "business_id": business or it.w["business_id"], "shop_id": shop or it.w["a"],
              "shop_order_id": order["id"], "seq": seq, "record_type": "payment", "method": "cash",
              "original_record_id": None, "payment_record_id": None, "amount_cents": order["total_cents"],
              "effect_cents": order["total_cents"], "currency": order["currency"], "commission_cents": None,
              "net_to_shop_cents": None, "commission_status": None, "rail_ref": None, "reason": None,
              "actor_user_uuid": actor, "actor_role": role, "permission": CASH, "delegation_id": None,
              "correlation_id": "c10-auth-direct", "state_before": before, "state_after": "paid",
              "classification": "confidential", "prev_hash": prev}
    values.update(over)
    if "row_hash" not in values:
        values["row_hash"] = financial_records.row_hash(FinancialRecord(**values))
    return values


def _settlement(conn, it, order, payment: dict, **over) -> dict:
    return _record(conn, it, order, record_type="settlement", method=None, original_record_id=payment["id"],
                   payment_record_id=payment["id"], effect_cents=0, commission_cents=0,
                   net_to_shop_cents=order["total_cents"], commission_status="not_assessed", state_after="settled",
                   actor=payment["actor_user_uuid"], role=payment["actor_role"],
                   delegation_id=payment["delegation_id"], permission=payment["permission"], **over)


def _grant_values(it, granter, staff, *, shop="a", actions=(CASH,), business=None, w=None):
    w = w or it.w
    b = business or w["business_id"]
    return {"id": str(uuid.uuid4()), "b": b, "s": w[shop], "g": granter,
            "gm": it.members.get((granter, b), it.members.get((w["manager_a"], b), "none")), "st": staff,
            "sm": it.members.get((staff, b), it.members.get((w["cashier"], b), "none")),
            "a": json.dumps(list(actions))}


def _as(it, principal):
    """A commerce_app connection, in a transaction, with ``principal`` database-verified."""
    conn = it.engine("commerce_app").connect()
    conn.begin()
    establish(it, conn, principal)
    return conn


# ----------------------------- 0. the environment -----------------------------

def test_00_the_run_is_a_disposable_database_with_the_production_role_model(it):
    with it.engine("commerce_app").connect() as c:
        who = c.execute(text("SELECT current_user, session_user, current_database(), version(), "
                             "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user), "
                             "(SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user)")).one()
    _say(f"runtime role={who[0]} session_user={who[1]} database={who[2]} (disposable) superuser={who[4]} "
         f"bypassrls={who[5]}")
    _say(f"server: {who[3].split(',')[0]}")
    assert who[0] == it.role("commerce_app") and who[4] is False and who[5] is False
    assert who[2].startswith("c10auth_")                         # created by this module, dropped after it
    assert os.environ.get("COMMERCE_TEST_DB", "sqlite") in ("sqlite", "postgres")
    # NO authority in force after the fixture's TEST-ONLY one was withdrawn; NO Owner key but this module's synthetic
    assert _in_force(it) == []
    with it.engine("owner").connect() as c:
        keys = c.execute(text("SELECT kid, issuer, in_force FROM pe_auth.key_status(:a) WHERE issuer = :i"),
                         {"a": A.AUD_COMMERCE, "i": A.ISSUER_PROJECT_OWNER}).all()
    assert [k[0] for k in keys] == [it.test_owner.kid] and it.test_owner.kid.startswith("test-owner-")


# ----------------------------- 1–13: NO Owner-approved authority in force -----------------------------

def test_01_without_authority_a_manager_cannot_insert_a_payment_record(it):
    order = it.orders[0]
    c = _as(it, it.w["manager_a"])
    try:
        word = _refused(c, INSERT, (RLS, "does not hold this financial action"),
                        **_record(c, it, order, actor=it.w["manager_a"]))
        _say(f"01 manager cash payment (commerce_app): refused — {word}")
    finally:
        c.rollback(); c.close()
    with it.engine("owner").connect() as c, c.begin():                 # whoever writes: the guard refuses
        _refused(c, INSERT, "does not hold this financial action", **_record(c, it, order, actor=it.w["manager_a"]))
        c.rollback()
    assert scalar(it, "SELECT count(*) FROM financial_records") == 0


def test_02_without_authority_a_manager_cannot_insert_a_delegation(it):
    c = _as(it, it.w["manager_a"])
    try:
        word = _refused(c, GRANT_SQL, (RLS, "no Owner-approved authority in force"),
                        **_grant_values(it, it.w["manager_a"], it.w["cashier"]))
        _say(f"02 manager delegation (commerce_app): refused — {word}")
    finally:
        c.rollback(); c.close()
    with it.engine("owner").connect() as c, c.begin():
        _refused(c, GRANT_SQL, "no Owner-approved authority in force",
                 **_grant_values(it, it.w["manager_a"], it.w["cashier"]))
        c.rollback()


def test_03_a_staff_member_cannot_insert_a_record_without_a_valid_delegation(it):
    order = it.orders[1]
    c = _as(it, it.w["cashier"])
    try:
        _refused(c, INSERT, (RLS, "ck_financial_records_actor"),
                 **_record(c, it, order, actor=it.w["cashier"], role="staff"))
        # its delegation exists and is in force by window — but no authority makes the action lendable
        word = _refused(c, INSERT, (RLS, "not lendable"),
                        **_record(c, it, order, actor=it.w["cashier"], role="staff", delegation_id=it.grant["id"]))
        _say(f"03 staff record under a delegation, no authority: refused — {word}")
    finally:
        c.rollback(); c.close()


def _wait_until(iso: str, extra: float = 1.0) -> None:
    import time
    deadline = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    time.sleep(max(0.0, (deadline - datetime.now(timezone.utc)).total_seconds()) + extra)


def test_04_an_expired_delegation_is_refused_while_the_staff_session_is_valid(it):
    _wait_until(it.short["expires_at"])
    order = it.orders[2]
    for authority_in_force in (False, True):
        with (authority() if authority_in_force else _nothing()):
            c = _as(it, it.w["cashier"])          # a fresh, valid, database-verified session of the same person
            try:
                word = _refused(c, INSERT, (RLS, "not in force for this person"),
                                **_record(c, it, order, actor=it.w["cashier"], role="staff",
                                          delegation_id=it.short["id"]))
                _say(f"04 expired delegation (authority in force={authority_in_force}): refused — {word}")
            finally:
                c.rollback(); c.close()


def test_05_a_revoked_delegation_is_refused_while_the_staff_session_is_valid(it):
    order = it.orders[2]
    for authority_in_force in (False, True):
        with (authority() if authority_in_force else _nothing()):
            c = _as(it, it.w["cashier"])
            try:
                word = _refused(c, INSERT, (RLS, "not in force for this person"),
                                **_record(c, it, order, actor=it.w["cashier"], role="staff",
                                          delegation_id=it.revoked["id"]))
                _say(f"05 revoked delegation (authority in force={authority_in_force}): refused — {word}")
            finally:
                c.rollback(); c.close()


def test_06_a_manager_cannot_delegate_an_action_it_does_not_hold(it):
    for document, actions, label in ((None, [CASH], "no authority"), (NARROW, [REFUND], "held, not lendable"),
                                     (NARROW, [REVERSAL], "not held"), (NARROW, [CASH, RAIL], "one not held")):
        with (authority(document) if document else _nothing()):
            c = _as(it, it.w["manager_a"])
            try:
                word = _refused(c, GRANT_SQL, (RLS, "no Owner-approved authority", "lends only actions it holds"),
                                **_grant_values(it, it.w["manager_a"], it.w["cashier"], actions=actions))
                _say(f"06 delegate {actions} ({label}): refused — {word}")
            finally:
                c.rollback(); c.close()


def test_07_a_manager_cannot_delegate_beyond_the_scope_of_its_authority(it):
    w = it.w
    with authority():
        c = _as(it, w["manager_a"])
        try:
            # another shop of the same business (its membership covers branch A only)
            _refused(c, GRANT_SQL, (RLS, "granted by a Manager"),
                     **_grant_values(it, w["manager_a"], w["cashier"], shop="b"))
            # a window that outlasts the authority of the Manager's own membership is refused by the guard when the
            # membership has an end; a delegation of an action outside the payments area is never lendable
            _refused(c, GRANT_SQL, (RLS, "payment actions only"),
                     **_grant_values(it, w["manager_a"], w["cashier"], actions=("records.receipt.read",)))
        finally:
            c.rollback(); c.close()
    _say("07 delegation to another shop / outside the payment actions: refused")


def test_08_no_actor_can_create_an_onward_delegation(it):
    w = it.w
    with authority():
        for who, values, words in (
                (w["cashier"], _grant_values(it, w["cashier"], w["staff_a"]), (RLS, "granted by a Manager")),
                (w["manager_a"], _grant_values(it, w["manager_a"], w["cashier"], actions=(GRANT,)),
                 (RLS, "payment actions only")),
                (w["manager_a"], _grant_values(it, w["manager_a"], w["manager"]), "recipient is a Staff member"),
                (w["owner"], _grant_values(it, w["owner"], w["cashier"]), (RLS, "granted by a Manager"))):
            c = _as(it, who)
            try:
                _refused(c, GRANT_SQL, words, **values)
            finally:
                c.rollback(); c.close()
        # and the migration credential cannot either (the guard binds every writer)
        with it.engine("owner").connect() as c, c.begin():
            _refused(c, GRANT_SQL, "granted by a Manager", **_grant_values(it, w["cashier"], w["staff_a"]))
            c.rollback()
    _say("08 onward delegation (Staff grants, lending the grant key, a Manager recipient, the Owner): refused")


def test_09_a_manager_cannot_write_or_delegate_across_shops_or_businesses(it):
    w, w2 = it.w, it.w2
    with authority():
        c = _as(it, w["manager_a"])
        try:
            _refused(c, INSERT, (RLS, "not an order of the shop"),
                     **_record(c, it, it.order_b, actor=w["manager_a"], shop=w["b"]))
            _refused(c, INSERT, (RLS, "not an order of the shop"),
                     **_record(c, it, it.order_2, actor=w["manager_a"], shop=w2["a"], business=w2["business_id"]))
            _refused(c, GRANT_SQL, (RLS, "granted by a Manager", "recipient is a Staff member"),
                     **_grant_values(it, w["manager_a"], w2["cashier"], w=w2))
        finally:
            c.rollback(); c.close()
        c = _as(it, w2["manager_a"])
        try:
            _refused(c, INSERT, (RLS, "not an order of the shop"),
                     **_record(c, it, it.orders[3], actor=w2["manager_a"]))
        finally:
            c.rollback(); c.close()
    _say("09 cross-shop and cross-business writes and delegations: refused")


def test_10_the_owner_cannot_insert_financial_records(it):
    for authority_in_force in (False, True):
        with (authority() if authority_in_force else _nothing()):
            c = _as(it, it.w["owner"])
            try:
                _refused(c, INSERT, (RLS, "the Owner reads the financial records"),
                         **_record(c, it, it.orders[4], actor=it.w["owner"]))
                _refused(c, INSERT, (RLS, "the Owner reads the financial records"),
                         **_record(c, it, it.orders[4], actor=it.w["owner"], role="manager"))
            finally:
                c.rollback(); c.close()
            with it.engine("owner").connect() as c, c.begin():
                _refused(c, INSERT, "the Owner reads the financial records",
                         **_record(c, it, it.orders[4], actor=it.w["owner"]))
                c.rollback()
    _say("10 the Owner: refused with and without an authority in force, as commerce_app and as the table owner")


def test_11_financial_action_attribution_cannot_be_forged(it):
    w = it.w
    with authority():
        c = _as(it, w["manager_a"])
        try:
            _refused(c, INSERT, (RLS, "attributed to the verified person"),
                     **_record(c, it, it.orders[5], actor=w["manager"]))
            # a Manager posing as the Staff member, through the Staff member's delegation
            _refused(c, INSERT, (RLS, "attributed to the verified person", "not in force for this person"),
                     **_record(c, it, it.orders[5], actor=w["cashier"], role="staff", delegation_id=it.grant["id"]))
            _refused(c, INSERT, (RLS, "not in force for this person"),
                     **_record(c, it, it.orders[5], actor=w["manager_a"], role="staff", delegation_id=it.grant["id"]))
        finally:
            c.rollback(); c.close()
        c = _as(it, w["cashier"])
        try:                                      # a Staff member claiming the Manager role
            _refused(c, INSERT, (RLS,), **_record(c, it, it.orders[5], actor=w["cashier"], role="manager"))
        finally:
            c.rollback(); c.close()
    _say("11 forged actor / role / delegation attribution: refused")


def test_12_a_caller_cannot_bypass_the_action_authority_with_another_permission_name(it):
    w, order = it.w, it.orders[6]
    with authority(NARROW):                       # the Manager holds cash + refund; the rail is NOT held
        c = _as(it, w["manager_a"])
        try:
            # a rail payment labelled as the cash permission the Manager holds
            _refused(c, INSERT, "the permission is the one this kind of record is written under",
                     **_record(c, it, order, actor=w["manager_a"], method="rail", permission=CASH))
            # the rail payment under its own name: not held
            _refused(c, INSERT, "does not hold this financial action",
                     **_record(c, it, order, actor=w["manager_a"], method="rail", permission=RAIL))
            # a cash payment labelled with an unrelated / unknown permission
            for name in (REFUND, "payments.anything", "staff.delegation.grant"):
                _refused(c, INSERT, "the permission is the one this kind of record is written under",
                         **_record(c, it, order, actor=w["manager_a"], permission=name))
        finally:
            c.rollback(); c.close()
        c = _as(it, w["cashier"])                 # the cashier holds a delegation of cash + refund
        try:                                      # refund is NOT lendable under NARROW: refused at use time too
            _refused(c, INSERT, "the permission is the one this kind of record is written under",
                     **_record(c, it, order, actor=w["cashier"], role="staff", delegation_id=it.grant["id"],
                               method="rail", permission=CASH))
        finally:
            c.rollback(); c.close()
    _say("12 another permission name for the same record: refused")


def test_13_hash_chain_append_only_and_reconciliation_remain_enforced(it):
    w, order = it.w, it.orders[7]
    with authority():
        c = _as(it, w["manager_a"])
        try:
            payment = _record(c, it, order, actor=w["manager_a"])
            _refused(c, INSERT, "row_hash is not the hash", **{**payment, "row_hash": "0" * 64})
            _accepted(c, INSERT, **payment)
            settlement = _settlement(c, it, order, payment)
            _refused(c, INSERT, "settles the payment of its order, in full",
                     **_settlement(c, it, order, payment, amount_cents=1))
            _accepted(c, INSERT, **settlement)
            refund = dict(record_type="refund", method=None, original_record_id=payment["id"],
                          payment_record_id=payment["id"], permission=REFUND, reason="synthetic",
                          state_after="refunded", amount_cents=order["total_cents"] + 1,
                          effect_cents=-(order["total_cents"] + 1))
            _refused(c, INSERT, ("between zero and its payment", "ck_financial_records"),
                     **_record(c, it, order, actor=w["manager_a"], **refund))
            _refused(c, "UPDATE financial_records SET reason = 'x' WHERE id = :i", ("permission denied", "append-only"),
                     i=payment["id"])
            _refused(c, "DELETE FROM financial_records WHERE id = :i", ("permission denied", "append-only"),
                     i=payment["id"])
            with Session(bind=c) as db:
                chain = financial_records.chain(db, order["id"])
                assert len(chain) == 2 and financial_records.verify_chain(chain)
                assert financial_records.totals(chain)["reconciles"]
        finally:
            c.rollback(); c.close()
    with it.engine("owner").connect() as c, c.begin():
        _refused(c, "UPDATE owner_decisions SET recorded_by = 'x'", "append-only")
        _refused(c, "DELETE FROM owner_decisions", "append-only")
        _refused(c, "TRUNCATE financial_records CASCADE", "append-only")
        c.rollback()
    _say("13 forged hash, partial settlement, net beyond payment, UPDATE / DELETE / TRUNCATE: refused")


# ----------------------------- positive paths: a SYNTHETIC, TEST-ONLY Owner-approved authority -------------------

def test_positive_manager_and_staff_paths_under_a_test_only_authority_and_none_after_withdrawal(it):
    w = it.w
    with authority():
        assert {r[0] for r in _in_force(it)} == fa.MANAGER_KEYS
        order = it.orders[8]
        c = _as(it, w["manager_a"])
        try:
            payment = _record(c, it, order, actor=w["manager_a"])
            _accepted(c, INSERT, **payment)
            _accepted(c, INSERT, **_settlement(c, it, order, payment))
            granted = _grant_values(it, w["manager_a"], w["cashier"], actions=(CASH,))
            _accepted(c, GRANT_SQL, **granted)
            c.commit()
        finally:
            c.close()
        order2 = it.orders[9]
        c = _as(it, w["cashier"])
        try:
            payment = _record(c, it, order2, actor=w["cashier"], role="staff", delegation_id=granted["id"])
            _accepted(c, INSERT, **payment)
            _accepted(c, INSERT, **_settlement(c, it, order2, payment))
            c.commit()
        finally:
            c.close()
    _say("P1 under the TEST-ONLY authority: Manager payment + settlement + delegation, Staff payment under it: accepted")
    # withdrawn: the SAME delegation, the SAME person, a new order — refused; the Manager too
    assert _in_force(it) == []
    with serving(it) as make_client:
        extra = place(make_client(), w, customer="au-buyer-after")
    c = _as(it, w["cashier"])
    try:
        _refused(c, INSERT, (RLS, "not lendable"),
                 **_record(c, it, extra, actor=w["cashier"], role="staff", delegation_id=granted["id"]))
    finally:
        c.rollback(); c.close()
    c = _as(it, w["manager_a"])
    try:
        _refused(c, INSERT, (RLS, "does not hold"), **_record(c, it, extra, actor=w["manager_a"]))
    finally:
        c.rollback(); c.close()
    _say("P1 after withdrawal: the same Staff delegation and the Manager: refused")


def test_the_application_and_the_database_agree_on_every_decision(it):
    """For no authority, a narrow and a full TEST-ONLY authority: what the application decides (fa.current →
    evaluate / delegable, the engine of every financial route) is exactly what PostgreSQL accepts."""
    w = it.w
    cases = []
    for label, document in (("none", None), ("narrow", NARROW), ("full", TEST_AUTHORITY)):
        with (authority(document) if document else _nothing()):
            with Session(bind=it.engine("commerce_app")) as db:
                app_view = fa.current(db)
            for method, permission in (("cash", CASH), ("rail", RAIL)):
                app = fa.evaluate(permission, "manager", app_view) == "allowed"
                c = _as(it, w["manager_a"])
                try:
                    try:
                        _accepted(c, INSERT, **_record(c, it, it.orders[0], actor=w["manager_a"], method=method,
                                                       permission=permission))
                        db_ok = True
                    except DBAPIError:
                        db_ok = False
                finally:
                    c.rollback(); c.close()
                cases.append((label, f"manager {permission}", app, db_ok))
            for action in (CASH, REFUND):
                app = fa.evaluate(GRANT, "manager", app_view) == "allowed" and fa.delegable(action, app_view)
                c = _as(it, w["manager_a"])
                try:
                    try:
                        _accepted(c, GRANT_SQL, **_grant_values(it, w["manager_a"], w["cashier"], actions=(action,)))
                        db_ok = True
                    except DBAPIError:
                        db_ok = False
                finally:
                    c.rollback(); c.close()
                cases.append((label, f"delegate {action}", app, db_ok))
    for case in cases:
        _say(f"agreement {case[0]:>6} {case[1]:<34} application={case[2]} database={case[3]}")
    assert all(app == db for _l, _w, app, db in cases), cases
    assert [c for c in cases if c[0] == "none" and (c[2] or c[3])] == []           # nothing without a decision
    assert any(c[2] and c[3] for c in cases if c[0] == "full")


# ----------------------------- the Owner decision itself -----------------------------

def test_an_owner_decision_needs_the_project_owners_database_verified_signature(it):
    doc = ODS.text_of(TEST_AUTHORITY)
    h = OD.digest(doc)
    owner = it.test_owner
    before = scalar(it, "SELECT count(*) FROM owner_decisions")
    eng = it.engine("owner")
    # 1. the migration credential alone, with a well-formed row and a text "approval"
    with eng.connect() as c, c.begin():
        _refused(c, DECISION_SQL, "database-verified assertion of the Project Owner",
                 k="financial_authority", d=ODS.text_of({**TEST_AUTHORITY, "approval_reference": "Owner said yes"}),
                 h=OD.digest(ODS.text_of({**TEST_AUTHORITY, "approval_reference": "Owner said yes"})), o=owner.kid)
        c.rollback()
    # 2. a JSON document that declares itself approved, still without a signature
    declared = ODS.text_of({**TEST_AUTHORITY, "status": "approved", "note": "APPROVED by the Owner"})
    with eng.connect() as c, c.begin():
        _refused(c, DECISION_SQL, "database-verified assertion", k="financial_authority", d=declared,
                 h=OD.digest(declared), o=owner.kid)
        c.rollback()
    # 3. the Owner's key, signing ANOTHER document / another kind / naming another key
    for claims, word in (({"dsh": "0" * 64}, "does not sign this decision"),
                         ({"dkd": "something_else"}, "does not sign this decision"),
                         ({"okid": "not-the-owner"}, "the Project-Owner key")):
        with eng.connect() as c, c.begin():
            A.establish(c, owner.sign("financial_authority", doc, **claims), A.AUD_COMMERCE)
            _refused(c, DECISION_SQL, word, k="financial_authority", d=doc, h=h, o=owner.kid)
            c.rollback()
    # 4. the session authority's key (a TENANT assertion) presented by the migrator: refused by pe_auth itself
    with eng.connect() as c, c.begin():
        with pytest.raises(DBAPIError):
            with c.begin_nested():
                A.establish(c, it.signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject="anyone",
                                              cnf=A.process_presenter().jwk()), A.AUD_COMMERCE)
        c.rollback()
    # 5. a signed PROPOSAL, a decision giving the Owner or Staff something, a lent action not held: refused
    for bad, word in (({**TEST_AUTHORITY, "status": "PROPOSAL"}, "is no proposal"),
                      ({**TEST_AUTHORITY, "owner": {CASH: "allowed"}}, "is no proposal"),
                      ({"manager": {"records.receipt.read": "allowed"}}, "only the financial writes of the catalogue"),
                      ({"manager": {GRANT: "approval_required"}}, "only the financial writes of the catalogue"),
                      ({"manager": {CASH: "denied"}, "delegable": [CASH]}, "lends only payment actions it holds"),
                      ({"manager": {GRANT: "allowed"}, "delegable": [GRANT]}, "lends only payment actions it holds")):
        text_ = ODS.text_of(bad)
        with eng.connect() as c, c.begin():
            A.establish(c, owner.sign("financial_authority", text_), A.AUD_COMMERCE)
            _refused(c, DECISION_SQL, word, k="financial_authority", d=text_, h=OD.digest(text_), o=owner.kid)
            c.rollback()
    # 6. the runtime role cannot write a decision at all, even with a principal
    c = _as(it, it.w["owner"])
    try:
        _refused(c, DECISION_SQL, ("permission denied", RLS), k="financial_authority", d=doc, h=h, o=owner.kid)
    finally:
        c.rollback(); c.close()
    assert scalar(it, "SELECT count(*) FROM owner_decisions") == before
    # 7. the signed decision: recorded, verified fields filled BY THE DATABASE
    with eng.begin() as c:
        decision_id = OD.record(c, kind="financial_authority", document_text=doc, owner_kid=owner.kid,
                                assertion=owner.sign("financial_authority", doc))
    row = rows(it, "SELECT verified_issuer, verified_subject, recorded_by, document_sha256 FROM owner_decisions "
                   "WHERE id = :i", i=decision_id)[0]
    assert row == (A.ISSUER_PROJECT_OWNER, ODS.SUBJECT, it.model.migrator, h)
    assert {r[0] for r in _in_force(it)} == fa.MANAGER_KEYS
    decide(WITHDRAWN)
    assert _in_force(it) == []
    _say("D  owner decision: unsigned / self-declared / mis-signed / tenant-key / proposal / overreaching / runtime: "
         "refused; the signed synthetic decision: recorded and verified by the database")


def test_revoking_the_owner_key_withdraws_every_decision_signed_with_it(it):
    second = ODS.TestOwner("revocable-" + uuid.uuid4().hex[:6])
    admin = create_engine(it.url(), isolation_level="AUTOCOMMIT")
    try:
        with admin.begin() as c:
            second.register(c, it.model.migrator)
        doc = ODS.text_of(TEST_AUTHORITY)
        # two Project-Owner keys in force: NO decision is recorded — a claimed okid could name the other key
        for signer, claimed in ((second, second.kid), (second, it.test_owner.kid), (it.test_owner, it.test_owner.kid)):
            with it.engine("owner").connect() as c, c.begin():
                A.establish(c, signer.sign("financial_authority", doc, okid=claimed), A.AUD_COMMERCE)
                _refused(c, DECISION_SQL, "exactly one Project-Owner key is in force", k="financial_authority",
                         d=doc, h=OD.digest(doc), o=claimed)
                c.rollback()
        _say("D  two Project-Owner keys in force (any okid claimed): refused")
        # rotation: the first key is revoked; the second is then the only one in force
        with admin.begin() as c:
            assert A.revoke_key(c, it.test_owner.kid, "synthetic rotation of the test Owner key")
        with it.engine("owner").begin() as c:
            OD.record(c, kind="financial_authority", document_text=doc, owner_kid=second.kid,
                      assertion=second.sign("financial_authority", doc))
        assert {r[0] for r in _in_force(it)} == fa.MANAGER_KEYS
        with Session(bind=it.engine("commerce_app")) as db:
            assert fa.current(db) is not None
        with admin.begin() as c:
            assert A.revoke_key(c, second.kid, "synthetic revocation of a test Owner key")
        assert _in_force(it) == []                       # the decision is still the latest; its key is not in force
        with Session(bind=it.engine("commerce_app")) as db:
            assert fa.current(db) is None
        c = _as(it, it.w["manager_a"])
        try:
            _refused(c, INSERT, (RLS, "does not hold"), **_record(c, it, it.orders[0], actor=it.w["manager_a"]))
        finally:
            c.rollback(); c.close()
    finally:
        admin.dispose()
    _say("D  revoked Owner key: the decision signed with it is no longer in force (application and database)")


class _nothing:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


# ----------------------------- upgrade from the first M10 release (e2b7e038) -----------------------------

def test_the_upgrade_from_the_first_m10_release_is_additive_idempotent_and_fails_closed_without_its_guards():
    """A database as e2b7e038 left it — the M10 tables WITHOUT ``commission_status``, no ``owner_decisions``, no
    authority view, the old policies — holding a paid sale written under the old rules, is upgraded by the project's
    own path (create_tables as the owner + the grants) twice: the corrections arrive, the old rows are untouched
    (append-only: never rewritten, their hashes still verify), and readiness refuses the database while a correction
    is missing."""
    from PE.commerce.core import rls
    from PE.commerce.core.database import create_tables
    from PE.commerce.core.schema_check import DatabaseNotReady, verify_database
    from PE.ops.db import privileges as P
    up = build_database("c10up2")
    try:
        owner = up.engine("owner")
        with serving(up) as make_client:
            client = make_client()
            w = build(client, "uq")
            up.w = w
            order = place(client, w)
        # → the e2b7e038 shape: drop what this release adds
        with owner.begin() as c:
            c.execute(text("DROP VIEW commerce_financial_authority_in_force CASCADE"))   # takes the new policies
            c.execute(text("DROP TABLE owner_decisions CASCADE"))
            c.execute(text("DROP FUNCTION owner_decisions_guard()"))
            for table in ("financial_records", "shop_receipts"):
                c.execute(text(f"ALTER TABLE {table} DROP COLUMN commission_status CASCADE"))
        with pytest.raises(DatabaseNotReady) as exc:                       # the previous release is NOT ready
            verify_database(up.engine("commerce_app"))
        _say(f"U  e2b7e038-shape database refused by readiness: {sorted(exc.value.findings)[:3]} …")
        # a sale of the old release (its guard and policy admitted a Manager in scope: the defect) — written here by
        # the table owner with the old record shape, as such a database would hold it
        with owner.begin() as c:
            c.execute(text("ALTER TABLE financial_records DISABLE TRIGGER trg_financial_records_guard"))
            old = {k: v for k, v in _record(c, up, order, actor=w["manager_a"]).items() if k != "commission_status"}
            old["row_hash"] = financial_records.row_hash(FinancialRecord(**old))
            c.execute(text(f"INSERT INTO financial_records ({', '.join(old)}) VALUES ({', '.join(':' + k for k in old)})"),
                      old)
            c.execute(text("ALTER TABLE financial_records ENABLE TRIGGER trg_financial_records_guard"))
        before = rows(up, "SELECT id, row_hash FROM financial_records ORDER BY id")
        for run in (1, 2):
            create_tables(bind=owner, model=up.model)
            with owner.begin() as c:
                P.apply_grants(c, up.model)
            with owner.connect() as c:
                assert P.audit(c, up.model) == [] and rls.findings(c) == [], run
            verify_database(up.engine("commerce_app"))
            assert rows(up, "SELECT id, row_hash FROM financial_records ORDER BY id") == before, run
        constraints = dict(rows(up, "SELECT conname, convalidated FROM pg_constraint WHERE conname IN "
                                    "('ck_financial_records_commission_status', 'ck_shop_receipts_commission_status')"))
        assert constraints == {"ck_financial_records_commission_status": False,
                               "ck_shop_receipts_commission_status": False}          # bind NEW rows only
        assert rows(up, "SELECT commission_status FROM financial_records") == [(None,)]
        with owner.connect() as c:
            with Session(bind=c) as db:
                assert financial_records.verify_chain(financial_records.chain(db, order["id"]))
        assert _in_force(up) == [] and scalar(up, "SELECT count(*) FROM owner_decisions") == 0
        # the upgraded database still refuses the defect: a Manager with no Owner decision writes nothing
        with serving(up) as make_client:
            fresh = place(make_client(), w, customer="uq-buyer-after")
        c = _as(up, w["manager_a"])
        try:
            _refused(c, INSERT, (RLS, "does not hold"), **_record(c, up, fresh, actor=w["manager_a"]))
        finally:
            c.rollback(); c.close()
        _say("U  upgrade from the e2b7e038 shape: additive, idempotent (2 runs), old rows and hashes untouched, "
             "new CHECKs NOT VALID (new rows only), no authority in force")
    finally:
        drop_database(up)


# ----------------------------- the order's financial state word (2026-12-17) -----------------------------

def test_the_order_state_view_answers_only_for_the_orders_customer_and_the_shops_people(it):
    """commerce_shop_order_financial_states: the one word (none | paid | settled | …) for exactly those who can read
    the order — its customer, the Owner and the shop's members in force (a Staff member included, who still cannot
    read a single financial record) — and no row for anybody else. Direct SQL as commerce_app."""
    w = it.w
    paid = rows(it, "SELECT r.shop_order_id, o.buyer_uuid FROM financial_records r JOIN shop_orders o "
                    "ON o.id = r.shop_order_id WHERE r.record_type = 'settlement' AND o.shop_id = :s LIMIT 1", s=w["a"])
    assert paid, "an earlier test of this module settled an order of branch A"
    order_id, buyer = paid[0]
    unpaid = it.orders[0]["id"] if it.orders[0]["id"] != order_id else it.orders[1]["id"]
    view = "SELECT financial_state FROM commerce_shop_order_financial_states WHERE shop_order_id = :o"

    def seen(principal, oid):
        c = _as(it, principal)
        try:
            return [r[0] for r in c.execute(text(view), {"o": oid})], \
                c.execute(text("SELECT count(*) FROM financial_records WHERE shop_order_id = :o"), {"o": oid}).scalar()
        finally:
            c.rollback(); c.close()

    for who in (buyer, w["owner"], w["manager_a"], w["staff_a"], w["cashier"]):
        assert seen(who, order_id)[0] == ["settled"], who
    assert seen(w["staff_a"], order_id)[1] == 0                 # the word, and still no financial record
    for who in (w["outsider"], w["manager_b"], w2_customer(it), None):
        assert seen(who, order_id)[0] == [], who
    assert seen(w["manager_a"], unpaid)[0] in (["none"], ["paid"], ["settled"])
    _say("S  order state view: customer, Owner, Manager, Staff see the word; outsiders, another branch, another "
         "business's customer and an unbound session see no row; Staff reads 0 financial records")


def w2_customer(it):
    return it.w2["customer"]
