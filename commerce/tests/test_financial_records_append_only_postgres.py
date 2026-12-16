"""M10 / WP-C10 on PostgreSQL — a database PROVISIONED AS PRODUCTION (ops/db/privileges.py COMMERCE: owner, migrator,
the restricted runtime role, the purpose roles; no test-harness policy), installed by the migration path
(core/database.create_tables as the owner), the real application served on ``commerce_app`` with a database-verified
principal per request.

  AC-C10-1  As ``commerce_app`` and every non-migrator role, UPDATE / DELETE / TRUNCATE of a financial record fails
            at the database — by GRANT (no such privilege for any runtime or purpose role) AND by TRIGGER (which
            refuses the owner of the tables too) — the per-role prohibited-operation matrix, for all seven tables.
  AC-C10-2  on PostgreSQL: the chain is verified by the database — a forged link, hash, total or writer is refused.
  AC-C10-3  at the database: a Staff member's record needs a delegation in force for that person, shop and action AT
            THAT STATEMENT; the Owner writes none; grants and revocations are held to their rules.
  Tenant isolation of every M10 table per principal and per role (commerce_weesstock: no row).
  Readiness: a database without one of the M10 guards, tables or the delegation view is refused at start-up.
  Install / upgrade: the M10 objects arrive through create_tables on a BASELINE (pre-M10) database, additively and
  idempotently, with every existing row and the M9 opening state untouched.

DISPOSABLE PostgreSQL only (COMMERCE_TEST_PG_URL); synthetic fixtures; cash only; nothing external is contacted.
"""
import json
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from PE.commerce.core import financial_authority as fa
from PE.commerce.core import rls, rls_financial
from PE.commerce.core.database import Base, create_tables
from PE.commerce.core.schema_check import DatabaseNotReady, verify_database
from PE.commerce.services import financial_records, receipt_outbox
from PE.ops.db import privileges as P

from .finance_support import CASH, REFUND, FakeInbox, authority, build, correct, delegate, pay, place, revoke
from .governance_support import API, auth
from .operations_pg_support import build_database, drop_database, establish, rows, scalar, serving
from .operations_support import ok
from .test_schema_postgis import _PG_URL

pytestmark = pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set")

TABLES = rls_financial.FINANCIAL_TABLES
RUNTIME_ROLES = ("commerce_app", "commerce_sweeper", "commerce_references", "commerce_staff", "commerce_ranking",
                 "commerce_weesstock")
A_COLUMN = {"financial_records": "reason", "financial_delegations": "reason",
            "financial_delegation_revocations": "reason", "shop_receipts": "shop_name", "receipt_outbox": "payload",
            "receipt_delivery_attempts": "status", "receipt_statutory_references": "reference"}


@pytest.fixture(scope="module")
def fin():
    it = build_database("c10fin")
    try:
        with serving(it) as make_client, authority():
            client = make_client()
            w = build(client, "pg")
            first, second, third = (place(client, w, customer=f"pg-buyer-{i}") for i in range(3))
            it.w, it.orders = w, [first, second, third]
            it.grant = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH, REFUND]).json()
            it.paid = pay(client, w["manager_a"], w["a"], first["id"], first["total_cents"]).json()
            it.refund = correct(client, w["manager_a"], w["a"], first["id"], "refunds",
                                {"amount_cents": 700, "reason": "synthetic refund"}).json()
            it.by_staff = pay(client, w["cashier"], w["a"], second["id"], second["total_cents"]).json()
            old = delegate(client, w["manager_a"], w["a"], w["staff_a"], [CASH]).json()
            it.revoked = revoke(client, w["owner"], w["a"], old["id"]).json()
        # the dispatcher, on its own role, delivers once to a fake consumer (so every table holds a row)
        from PE.commerce.core import tenancy
        tenancy.override_purpose_engines({"sweeper": it.engine("commerce_sweeper")})
        previous = receipt_outbox.set_transport(FakeInbox())
        try:
            assert receipt_outbox._tick()["delivered"] == 2
        finally:
            receipt_outbox.set_transport(previous)
            tenancy.override_purpose_engines({})
        # a statutory reference can only be written by the OWNER of the tables (no runtime role may: OD-34)
        with it.engine("owner").begin() as c:
            c.execute(text("INSERT INTO receipt_statutory_references (id, receipt_kind, receipt_id, scheme, reference, "
                           "recorded_by) VALUES ('c10-ref', 'shop_order', :r, 'synthetic', 'SYNTHETIC-REF', 'test')"),
                      {"r": it.paid["receipt"]["id"]})
        yield it
    finally:
        drop_database(it)


RLS = "row-level security"


def _refused(conn, sql: str, word, **params):
    """The statement is refused BY THE DATABASE, and the refusal says ``word`` (one of several words: a row guard
    runs before the row policy is checked, so a row that breaks both is refused by whichever speaks first)."""
    words = (word,) if isinstance(word, str) else tuple(word)
    with pytest.raises(DBAPIError) as exc:
        with conn.begin_nested():
            conn.execute(text(sql), params)
    assert any(w in str(exc.value) for w in words), f"{sql}\n→ {exc.value}"


# ----------------------------- the model -----------------------------

def test_the_financial_tables_are_classified_secured_guarded_and_the_role_model_is_clean(fin):
    assert set(TABLES) <= set(rls.TABLES) and set(TABLES) <= set(P.COMMERCE_ROW_SECURITY)
    assert set(rls.TABLES) == set(Base.metadata.tables) == set(P.COMMERCE_ROW_SECURITY)
    assert set(TABLES) <= set(P.COMMERCE.append_only) and set(rls_financial.CLASSIFICATION.values()) == {"confidential"}
    registered = {(g.table, g.trigger, g.function, g.tgtype) for g in P.COMMERCE.guards}
    assert set(rls_financial.FINANCIAL_GUARDS) <= registered, "a financial guard start-up would not check"
    assert {g[0] for g in rls_financial.FINANCIAL_GUARDS if g[2] == "commerce_append_only"} == set(TABLES)
    with fin.engine("owner").connect() as c:
        secured = {r[0]: (r[1], r[2]) for r in c.execute(text(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = ANY(:t)"),
            {"t": list(TABLES)})}
        assert secured == {t: (True, True) for t in TABLES}
        assert rls.findings(c) == [] and rls_financial.findings(c) == [] and P.audit(c, fin.model) == []
        # the guards and the view run with the CALLER's / the owner's rights: no SECURITY DEFINER function was added
        assert [r[0] for r in c.execute(text(
            "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' AND p.prosecdef AND p.proname = ANY(:f)"),
            {"f": list(rls_financial.FINANCIAL_FUNCTIONS)})] == []
        owner = c.execute(text("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = :v"),
                          {"v": rls_financial.FINANCIAL_VIEWS[0]}).scalar()
        assert owner == fin.model.owner
    for base in RUNTIME_ROLES:
        with fin.engine(base).connect() as c:
            assert P.runtime_self_check(c, append_only=fin.model.append_only, guards=fin.model.guards,
                                        migration_only=fin.model.migration_only) == [], base
    for table in TABLES:
        assert scalar(fin, f"SELECT count(*) FROM {table}") > 0, f"{table} holds no row to protect"


# ----------------------------- AC-C10-1: the per-role prohibited-operation matrix -----------------------------

@pytest.mark.parametrize("table", TABLES)
def test_ac_c10_1_update_delete_truncate_fail_for_every_role_by_grant_and_by_trigger(fin, table):
    column = A_COLUMN[table]
    statements = (f"UPDATE {table} SET {column} = {column}", f"DELETE FROM {table}", f"TRUNCATE {table} CASCADE")
    before = rows(fin, f"SELECT * FROM {table} ORDER BY 1")
    matrix = {}
    # 1. BY GRANT: no runtime or purpose role holds UPDATE, DELETE or TRUNCATE on the table …
    for base in RUNTIME_ROLES:
        role = fin.role(base)
        held = {p: scalar(fin, "SELECT has_table_privilege(:r, :t, :p)", r=role, t=table, p=p)
                for p in ("UPDATE", "DELETE", "TRUNCATE")}
        assert held == {"UPDATE": False, "DELETE": False, "TRUNCATE": False}, (base, held)
        # … and the statements fail as that role — with no principal, and (commerce_app) as each person concerned
        principals = [None] if base != "commerce_app" else [
            None, fin.w["owner"], fin.w["manager_a"], fin.w["cashier"], fin.w["customer"]]
        for who in principals:
            with fin.engine(base).connect() as c, c.begin():
                establish(fin, c, who if base == "commerce_app" else None)
                for sql in statements:
                    _refused(c, sql, "permission denied")
                    matrix[(base, who or "-", sql.split()[0])] = "refused: grant"
                c.rollback()
    # 2. BY TRIGGER: the OWNER of the tables (the migration credential's role, which holds every privilege) is
    #    refused by the append-only trigger — nobody rewrites financial history
    with fin.engine("owner").connect() as c, c.begin():
        for sql in statements:
            _refused(c, sql, "append-only")
            matrix[("owner", "-", sql.split()[0])] = "refused: trigger"
        c.rollback()
    # 3. THE TRIGGER BINDS A RUNTIME ROLE TOO: were the privilege ever granted by mistake, the trigger still refuses
    #    (granted on all seven: TRUNCATE … CASCADE reaches the tables that reference this one)
    everything = ", ".join(TABLES)
    with fin.engine("owner").begin() as c:
        c.execute(text(f"GRANT UPDATE, DELETE, TRUNCATE ON {everything} TO {fin.role('commerce_app')}"))
    try:
        with fin.engine("commerce_app").connect() as c, c.begin():
            establish(fin, c, fin.w["manager_a"])
            for sql in statements:
                _refused(c, sql, "append-only")
                matrix[("commerce_app+mistaken grant", fin.w["manager_a"], sql.split()[0])] = "refused: trigger"
            c.rollback()
    finally:
        with fin.engine("owner").begin() as c:
            c.execute(text(f"REVOKE UPDATE, DELETE, TRUNCATE ON {everything} FROM {fin.role('commerce_app')}"))
    assert len(matrix) == (5 + 5 + 1 + 1) * 3 and rows(fin, f"SELECT * FROM {table} ORDER BY 1") == before
    print(f"\n[AC-C10-1 {table}] {len(matrix)} prohibited operations refused: "
          f"{sum(v.endswith('grant') for v in matrix.values())} by grant, "
          f"{sum(v.endswith('trigger') for v in matrix.values())} by trigger")


# ----------------------------- the chain and the writer, judged by the database -----------------------------

def _record(fin, order, *, actor, role="manager", record_type="payment", **over):
    """A syntactically complete financial_records row for ``order`` (a dict of column values), hashed correctly —
    unless the test breaks it on purpose."""
    last = rows(fin, "SELECT seq, row_hash, state_after FROM financial_records WHERE shop_order_id = :o "
                     "ORDER BY seq DESC LIMIT 1", o=order["id"])
    seq, prev, before = (last[0][0] + 1, last[0][1], last[0][2]) if last else (0, None, "none")
    values = {"id": str(uuid.uuid4()), "business_id": fin.w["business_id"], "shop_id": fin.w["a"],
              "shop_order_id": order["id"], "seq": seq, "record_type": record_type, "method": "cash",
              "original_record_id": None, "payment_record_id": None, "amount_cents": order["total_cents"],
              "effect_cents": order["total_cents"], "currency": order["currency"], "commission_cents": None,
              "net_to_shop_cents": None, "rail_ref": None, "reason": None, "actor_user_uuid": actor,
              "actor_role": role, "permission": CASH, "delegation_id": None, "correlation_id": "c10-direct",
              "state_before": before, "state_after": "paid", "classification": "confidential", "prev_hash": prev}
    values.update(over)
    if "row_hash" not in values:
        from PE.commerce.models.finance import FinancialRecord
        values["row_hash"] = financial_records.row_hash(FinancialRecord(**values))
    return values


INSERT = ("INSERT INTO financial_records (" + ", ".join(
    ["id", "business_id", "shop_id", "shop_order_id", "seq", "record_type", "method", "original_record_id",
     "payment_record_id", "amount_cents", "effect_cents", "currency", "commission_cents", "net_to_shop_cents",
     "rail_ref", "reason", "actor_user_uuid", "actor_role", "permission", "delegation_id", "correlation_id",
     "state_before", "state_after", "classification", "prev_hash", "row_hash"]) + ") VALUES (" + ", ".join(
    ":" + c for c in ["id", "business_id", "shop_id", "shop_order_id", "seq", "record_type", "method",
                      "original_record_id", "payment_record_id", "amount_cents", "effect_cents", "currency",
                      "commission_cents", "net_to_shop_cents", "rail_ref", "reason", "actor_user_uuid", "actor_role",
                      "permission", "delegation_id", "correlation_id", "state_before", "state_after",
                      "classification", "prev_hash", "row_hash"]) + ")")


def test_the_database_refuses_a_forged_chain_link_hash_total_or_writer(fin):
    w, unpaid, paid_order = fin.w, fin.orders[2], fin.orders[0]
    payment_id = fin.paid["record"]["id"]
    with fin.engine("commerce_app").connect() as c, c.begin():
        establish(fin, c, w["manager_a"])
        ok_row = _record(fin, unpaid, actor=w["manager_a"])
        # a record whose hash is not the hash of its content
        _refused(c, INSERT, "row_hash is not the hash", **{**ok_row, "row_hash": "0" * 64})
        # a payment that is not the order's total; a chain that does not start at its beginning
        _refused(c, INSERT, "total of its order", **_record(fin, unpaid, actor=w["manager_a"], amount_cents=1,
                                                            effect_cents=1))
        _refused(c, INSERT, "begins with its payment", **_record(fin, unpaid, actor=w["manager_a"], seq=3,
                                                                 prev_hash="f" * 64))
        # attributed to somebody else than the verified person
        _refused(c, INSERT, (RLS, "attributed to the verified person"), **_record(fin, unpaid, actor=w["manager"]))
        # on a paid order: a second payment; a link that skips the chain; a refund above the net; a correction that
        # names another order's record
        _refused(c, INSERT, "one payment", **_record(fin, paid_order, actor=w["manager_a"]))
        refund = dict(record_type="refund", method=None, original_record_id=payment_id, payment_record_id=payment_id,
                      permission=REFUND, reason="forged", state_after="partially_refunded")
        _refused(c, INSERT, "continues the chain", **_record(fin, paid_order, actor=w["manager_a"], amount_cents=1,
                                                             effect_cents=-1, **{**refund, "prev_hash": "a" * 64}))
        _refused(c, INSERT, "between zero and its payment", **_record(
            fin, paid_order, actor=w["manager_a"], amount_cents=paid_order["total_cents"],
            effect_cents=-paid_order["total_cents"], **refund))
        other = fin.by_staff["record"]["id"]
        _refused(c, INSERT, "names the payment of its order", **_record(
            fin, paid_order, actor=w["manager_a"], amount_cents=1, effect_cents=-1,
            **{**refund, "payment_record_id": other, "original_record_id": other}))
        c.rollback()
    # the Owner — read-only — is refused by the policy as commerce_app, and by the guard whoever writes for it
    with fin.engine("commerce_app").connect() as c, c.begin():
        establish(fin, c, w["owner"])
        _refused(c, INSERT, (RLS, "the Owner reads the financial records"), **_record(fin, unpaid, actor=w["owner"]))
        c.rollback()
    with fin.engine("owner").connect() as c, c.begin():
        _refused(c, INSERT, "the Owner reads the financial records", **_record(fin, unpaid, actor=w["owner"]))
        c.rollback()
    # a customer, an outsider, a Manager of another branch: no row
    for who in (w["customer"], w["outsider"], w["manager_b"]):
        with fin.engine("commerce_app").connect() as c, c.begin():
            establish(fin, c, who)
            _refused(c, INSERT, (RLS, "not an order of the shop"), **_record(fin, unpaid, actor=who))
            c.rollback()
    assert scalar(fin, "SELECT count(*) FROM financial_records WHERE shop_order_id = :o", o=unpaid["id"]) == 0
    # the stored chains are intact, and each row is what the database's own hash says
    for order in (fin.orders[0], fin.orders[1]):
        with fin.engine("owner").connect() as c:
            from sqlalchemy.orm import Session
            with Session(bind=c) as db:
                chain = financial_records.chain(db, order["id"])
                assert chain and financial_records.verify_chain(chain) and financial_records.totals(chain)["reconciles"]


def test_ac_c10_3_the_database_refuses_a_staff_record_without_a_delegation_in_force(fin):
    w, unpaid = fin.w, fin.orders[2]
    staff = dict(actor=w["cashier"], role="staff")
    with fin.engine("commerce_app").connect() as c, c.begin():
        establish(fin, c, w["cashier"])
        # no delegation named; a delegation of another person; a revoked one; an action that was not lent
        _refused(c, INSERT, (RLS, "ck_financial_records_actor"), **_record(fin, unpaid, **staff))
        _refused(c, INSERT, (RLS, "not in force for this person"), **_record(fin, unpaid, delegation_id=fin.revoked["id"],
                                                                           **staff))
        # (2026-12-15: a payment row naming another action's permission is now refused first, as a forged name)
        _refused(c, INSERT, ("not in force for this person, shop and action",
                             "the permission is the one this kind of record is written under"), **_record(
            fin, unpaid, delegation_id=fin.grant["id"], permission="payments.reversal.issue", **staff))
        c.rollback()
    # a colleague cannot use the cashier's delegation
    with fin.engine("commerce_app").connect() as c, c.begin():
        establish(fin, c, w["staff_a"])
        _refused(c, INSERT, (RLS, "not in force for this person"), **_record(
            fin, unpaid, actor=w["staff_a"], role="staff", delegation_id=fin.grant["id"]))
        c.rollback()
    # a SHORT delegation: usable now, and refused by the database once its window has passed — the same
    # connection, the same verified person, no application code in between
    with serving(fin) as make_client, authority():
        short = delegate(make_client(), w["manager_a"], w["a"], w["cashier"], ["payments.cash.record"],
                         seconds=3).json()
    with fin.engine("commerce_app").connect() as c:
        with c.begin():
            establish(fin, c, w["cashier"])
            assert c.execute(text("SELECT count(*) FROM commerce_financial_delegations_in_force "
                                  "WHERE delegation_id = :d"), {"d": short["id"]}).scalar() == 1
            c.rollback()
        deadline = datetime.fromisoformat(short["expires_at"].replace("Z", "+00:00"))
        time.sleep(max(0.0, (deadline - datetime.now(timezone.utc)).total_seconds()) + 1.0)     # 1 s after expiry
        with c.begin():
            establish(fin, c, w["cashier"])
            _refused(c, INSERT, (RLS, "not in force for this person"), **_record(fin, unpaid, delegation_id=short["id"],
                                                                               **staff))
            assert c.execute(text("SELECT count(*) FROM commerce_financial_delegations_in_force "
                                  "WHERE delegation_id = :d"), {"d": short["id"]}).scalar() == 0
            c.rollback()
    # … and with the OWNER's rights (no principal, every privilege) the guard itself refuses the expired grant
    with fin.engine("owner").connect() as c, c.begin():
        _refused(c, INSERT, "not in force for this person, shop and action",
                 **_record(fin, unpaid, delegation_id=short["id"], **staff))
        c.rollback()
    # through the API, as the live session of the same person: 403, nothing written
    with serving(fin) as make_client, authority():
        r = pay(make_client(), w["cashier"], w["a"], unpaid["id"], unpaid["total_cents"], expect=None)
        # the long grant of the fixture still serves (the cashier holds two): the write succeeds under IT
        assert r.status_code == 201 and r.json()["record"]["delegation_id"] == fin.grant["id"]


def test_the_database_holds_grants_and_revocations_to_their_rules(fin):
    w = fin.w
    member = {r[0]: r[1] for r in rows(fin, "SELECT user_uuid, id FROM memberships WHERE revoked_at IS NULL")}
    grant = ("INSERT INTO financial_delegations (id, business_id, shop_id, granted_by, granter_membership_id, "
             "staff_user_uuid, staff_membership_id, actions, starts_at, expires_at, reason) VALUES (:id, :b, :s, :g, "
             ":gm, :st, :sm, :a, now(), now() + interval '1 hour', 'synthetic direct grant')")

    def values(granter, staff, shop="a", actions=("payments.cash.record",)):
        return {"id": str(uuid.uuid4()), "b": w["business_id"], "s": w[shop], "g": granter,
                "gm": member.get(granter, member[w["manager_a"]]), "st": staff,
                "sm": member.get(staff, member[w["cashier"]]), "a": json.dumps(list(actions))}

    for who, row, word in (
            (w["owner"], values(w["owner"], w["cashier"]), (RLS, "granted by a Manager")),      # the Owner never grants
            (w["cashier"], values(w["cashier"], w["staff_a"]), (RLS, "granted by a Manager")),  # Staff never grant
            (w["manager_a"], values(w["manager"], w["cashier"]), (RLS, "granted by the verified person")),
            (w["manager_a"], values(w["manager_a"], w["cashier"], shop="b"), (RLS, "granted by a Manager")),   # scope
            (w["manager_a"], values(w["manager_a"], w["manager"]), "recipient is a Staff member"),
            (w["manager_a"], values(w["manager_a"], w["outsider"]), "recipient is a Staff member"),
            (w["manager_a"], values(w["manager_a"], w["cashier"], actions=("staff.delegation.grant",)),
             "payment actions only"),
            (w["manager_a"], values(w["manager_a"], w["cashier"], actions=()), "payment actions only")):
        with fin.engine("commerce_app").connect() as c, c.begin():
            establish(fin, c, who)
            _refused(c, grant, word, **row)
            c.rollback()
    revocation = ("INSERT INTO financial_delegation_revocations (id, delegation_id, business_id, shop_id, revoked_by, "
                  "revoked_role, reason) VALUES (:id, :d, :b, :s, :by, :role, 'synthetic direct revocation')")
    base = {"d": fin.grant["id"], "b": w["business_id"], "s": w["a"]}
    for who, by, role, word in ((w["cashier"], w["cashier"], "manager", (RLS, "not a Manager whose membership")),
                                (w["manager_b"], w["manager_b"], "manager", (RLS, "names a delegation of the shop",
                                                                             "not a Manager whose membership")),
                                (w["manager_a"], w["manager_a"], "owner", "not the Owner"),
                                (w["manager_a"], w["owner"], "owner", (RLS, "attributed to the verified person"))):
        with fin.engine("commerce_app").connect() as c, c.begin():
            establish(fin, c, who)
            _refused(c, revocation, word, id=str(uuid.uuid4()), by=by, role=role, **base)
            c.rollback()
    # revoked once: the fixture's revoked grant cannot be revoked again, even by the Owner
    with fin.engine("commerce_app").connect() as c, c.begin():
        establish(fin, c, w["owner"])
        _refused(c, revocation, "uq_financial_delegation_revocations_once", id=str(uuid.uuid4()), by=w["owner"],
                 role="owner", d=fin.revoked["id"], b=w["business_id"], s=w["a"])
        c.rollback()
    # no runtime role writes a statutory reference (OD-34), and only the dispatcher's role appends an attempt
    with fin.engine("commerce_app").connect() as c, c.begin():
        establish(fin, c, w["manager_a"])
        _refused(c, "INSERT INTO receipt_statutory_references (id, receipt_kind, receipt_id, scheme, reference, "
                    "recorded_by) VALUES ('x', 'shop_order', :r, 'etims', 'X', 'me')", "row-level security",
                 r=fin.paid["receipt"]["id"])
        _refused(c, "INSERT INTO receipt_delivery_attempts (id, outbox_id, attempt, channel, status) "
                    "VALUES ('x', :o, 9, 'in_app', 'delivered')", "row-level security",
                 o=f"shop_order:{fin.paid['receipt']['id']}")
        c.rollback()


# ----------------------------- tenant isolation of the M10 tables -----------------------------

def test_each_principal_and_each_role_reaches_exactly_its_rows(fin):
    w = fin.w
    truth = {t: scalar(fin, f"SELECT count(*) FROM {t}") for t in TABLES}

    def counts(base, who=None):
        with fin.engine(base).connect() as c, c.begin():
            establish(fin, c, who if base == "commerce_app" else None)
            got = {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in TABLES}
            c.rollback()
        return got

    nothing = {t: 0 for t in TABLES}
    # no principal, an outsider, a Manager of another branch: no row of any M10 table
    for who in (None, w["outsider"], w["manager_b"]):
        assert counts("commerce_app", who) == nothing, who
    # the Owner (read-only) and the covering Manager: everything of the shop
    assert counts("commerce_app", w["owner"]) == truth
    assert counts("commerce_app", w["manager_a"]) == truth
    # a customer: the records and the receipt of ITS order, its event and that event's attempts — no delegation
    mine = counts("commerce_app", "pg-buyer-0")
    assert mine["financial_records"] == 3 and mine["shop_receipts"] == 1 and mine["receipt_outbox"] == 1
    assert mine["financial_delegations"] == 0 and mine["financial_delegation_revocations"] == 0
    assert mine["receipt_statutory_references"] == 1 and 0 < mine["receipt_delivery_attempts"] < truth[
        "receipt_delivery_attempts"]
    # a Staff member WITHOUT a delegation in force (its grant was revoked): its own grant and revocation, no record
    staff = counts("commerce_app", w["staff_a"])
    assert (staff["financial_records"], staff["shop_receipts"]) == (0, 0)
    assert (staff["financial_delegations"], staff["financial_delegation_revocations"]) == (1, 1)
    # the purpose roles: the dispatcher reads the outbox and the attempts — nothing else; every other role nothing.
    # commerce_weesstock reaches NO row of any M10 table (the contract: pe-commerce-financial-record/1)
    assert counts("commerce_sweeper") == {**nothing, "receipt_outbox": truth["receipt_outbox"],
                                          "receipt_delivery_attempts": truth["receipt_delivery_attempts"]}
    for base in ("commerce_references", "commerce_staff", "commerce_ranking", "commerce_weesstock"):
        assert counts(base) == nothing, base
    # the dispatcher recorded its purpose, under its own role
    assert rows(fin, "SELECT purpose, operation, db_role FROM service_purpose_records "
                     "WHERE operation = 'receipt_outbox.dispatch'") == [
        ("sweeper", "receipt_outbox.dispatch", fin.role("commerce_sweeper"))]
    # it cannot forge a delivery of an event that does not exist, nor touch a financial record
    with fin.engine("commerce_sweeper").connect() as c, c.begin():
        _refused(c, "INSERT INTO receipt_delivery_attempts (id, outbox_id, attempt, channel, status) "
                    "VALUES ('x', 'shop_order:none', 1, 'in_app', 'delivered')", "row-level security")
        _refused(c, "INSERT INTO receipt_outbox (id, receipt_kind, receipt_id, recipient_user_uuid, payload) "
                    "VALUES ('order:x', 'order', 'x', 'u', '{}')", "row-level security")
        c.rollback()


# ----------------------------- readiness: fail closed -----------------------------

def _repair(fin):
    """The migration path repairs what it owns (idempotent); re-enabling a trigger is an operator's act."""
    owner = fin.engine("owner")
    create_tables(bind=owner, model=fin.model)
    with owner.begin() as c:
        P.apply_grants(c, fin.model)
        c.execute(text("ALTER TABLE financial_delegations ENABLE TRIGGER trg_financial_delegations_guard"))


@pytest.mark.parametrize("damage,finding", [
    ("DROP TRIGGER trg_financial_records_append_only ON financial_records",
     "trg_financial_records_append_only"),
    ("DROP TRIGGER trg_financial_records_guard ON financial_records", "trg_financial_records_guard"),
    ("ALTER TABLE financial_delegations DISABLE TRIGGER trg_financial_delegations_guard",
     "trg_financial_delegations_guard"),
    ("DROP TRIGGER trg_shop_receipts_append_only ON shop_receipts", "trg_shop_receipts_append_only"),
    ("DROP TRIGGER trg_receipt_outbox_append_only ON receipt_outbox", "trg_receipt_outbox_append_only"),
    ("ALTER TABLE financial_records NO FORCE ROW LEVEL SECURITY", "row security is not FORCED on financial_records"),
    ("DROP POLICY pe_writer_insert ON financial_records", "pe_writer_insert on financial_records is missing"),
    ("GRANT UPDATE, DELETE ON financial_records TO {app}", "financial_records"),
    ("GRANT TRUNCATE ON shop_receipts TO {app}", "TRUNCATE"),
    ("DROP VIEW commerce_financial_delegations_in_force CASCADE",
     "financial view commerce_financial_delegations_in_force is missing"),
], ids=["no-append-only", "no-chain-guard", "guard-disabled", "receipt-rewritable", "outbox-rewritable",
        "rls-not-forced", "policy-missing", "update-grant", "truncate-grant", "view-missing"])
def test_start_up_refuses_a_database_that_misses_a_financial_protection(fin, damage, finding):
    """Readiness is fail-closed: production start-up (verify mode) refuses the database, naming the finding."""
    runtime = fin.engine("commerce_app")
    with fin.engine("owner").begin() as c:
        c.execute(text(damage.format(app=fin.role("commerce_app"))))
    try:
        with pytest.raises(DatabaseNotReady) as exc:
            verify_database(runtime)
        assert any(finding in f for f in exc.value.findings), exc.value.findings
    finally:
        _repair(fin)
    verify_database(runtime)                              # repaired by the migration path: ready again
    with fin.engine("owner").connect() as c:
        assert rls.findings(c) == [] and P.audit(c, fin.model) == []


def test_a_database_of_the_previous_release_is_refused_by_name(fin):
    from PE.commerce.core.schema_check import schema_findings
    with fin.engine(None).connect() as c:
        tx = c.begin()
        c.execute(text("DROP VIEW commerce_financial_delegations_in_force CASCADE"))
        c.execute(text("DROP TABLE " + ", ".join(TABLES) + " CASCADE"))
        missing = schema_findings(c)
        tx.rollback()
    assert {f"missing table {t}" for t in TABLES} <= set(missing)


# ----------------------------- install / upgrade from the baseline schema -----------------------------

def test_the_m10_upgrade_is_additive_idempotent_and_leaves_a_baseline_database_untouched():
    """A database as the BASELINE release left it (every table but the M10 ones, with rows) is upgraded by the
    project's own path — create_tables as the owner, then the grants — twice. Nothing existing is altered."""
    from .operations_pg_support import _admin
    from .test_tenant_isolation_postgres import Iso
    from PE.ops.db import assertions as A
    tag = uuid.uuid4().hex[:8]
    it = Iso(f"c10up_{tag}", P.COMMERCE.with_prefix(f"cu{tag}_"))
    _admin(f"CREATE DATABASE {it.name}")
    try:
        eng = create_engine(it.url())
        it.signer, pem = A.generate_signer(f"authority-{tag}", A.ISSUER_AUTHORITY)
        with eng.begin() as c:
            P.provision(c, it.model, log=lambda *_: None)
            A.register_key(c, kid=it.signer.kid, issuer=A.ISSUER_AUTHORITY, audience=A.AUD_COMMERCE, public_pem=pem,
                           purposes=["tenant"], presenters=[it.role("commerce_app")], max_lifetime_s=300)
        eng.dispose()
        owner = it.engine("owner")
        create_tables(bind=owner, model=it.model)
        with owner.begin() as c:
            P.apply_grants(c, it.model)
        # baseline data, written through the API as the people themselves (M7 – M9 only) — BEFORE the database is
        # reduced to the previous release's shape: today's code is never run on the old schema (production
        # upgrades the schema first), and the baseline rows are what the previous release would have written
        with serving(it) as make_client:
            client = make_client()
            w = build(client, "up")
            order = place(client, w)
            legacy = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                                    json={"title": "Synthetic baseline item", "price_cents": 4000, "stock_qty": 2,
                                          "pricing_mode": "fixed"}), 201)["id"]
        # … made a BASELINE database: the M10 objects removed (as if this release had never been installed)
        with owner.begin() as c:
            c.execute(text("DROP VIEW commerce_financial_delegations_in_force CASCADE"))
            c.execute(text("DROP VIEW commerce_financial_authority_in_force CASCADE"))
            for table in reversed(TABLES):
                c.execute(text(f"DROP TABLE {table} CASCADE"))
            c.execute(text("DROP TABLE owner_decisions CASCADE"))           # 2026-12-15: also not in the baseline
            # 2026-12-16 (C10 1A): the financial idempotency guard sits on a BASELINE table — drop its trigger too
            c.execute(text("DROP TRIGGER IF EXISTS trg_idempotency_keys_financial_guard ON idempotency_keys"))
            c.execute(text("ALTER TABLE idempotency_keys DROP COLUMN request_fingerprint CASCADE"))
            for fn in rls_financial.FINANCIAL_FUNCTIONS:
                c.execute(text(f"DROP FUNCTION IF EXISTS {fn}()"))
        with it.engine("commerce_app").connect() as c:
            missing = [f for f in __import__("PE.commerce.core.schema_check", fromlist=["x"]).schema_findings(c)]
            assert sorted(missing) == sorted([*(f"missing table {t}" for t in (*TABLES, "owner_decisions")),
                                              "table idempotency_keys lacks column(s) request_fingerprint"])
        existing = [r[0] for r in rows(it, "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                                           "AND tablename <> 'spatial_ref_sys' ORDER BY 1")]
        assert not set(existing) & {*TABLES, "owner_decisions"} and "shop_orders" in existing

        def snapshot():
            # each row's values as JSON, minus the one column this upgrade adds to a baseline table (C10 1A) — its
            # values on baseline rows are checked separately (NULL: never replayable as financial)
            return {t: rows(it, "SELECT md5(string_agg(md5((to_jsonb(x) - 'request_fingerprint')::text), '' "
                                "ORDER BY md5((to_jsonb(x) - 'request_fingerprint')::text))), count(*) "
                                f"FROM {t} x") for t in existing}

        def catalog():
            return (rows(it, "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull "
                             "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n "
                             "ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'r' "
                             "AND a.attnum > 0 AND NOT a.attisdropped AND c.relname = ANY(:t) ORDER BY 1, 2",
                         t=existing),
                    rows(it, "SELECT c.relname, t.tgname, t.tgenabled FROM pg_trigger t JOIN pg_class c "
                             "ON c.oid = t.tgrelid WHERE NOT t.tgisinternal AND c.relname = ANY(:t) ORDER BY 1, 2",
                         t=existing))

        data_before, catalog_before = snapshot(), catalog()
        assert data_before["shop_orders"][0][1] == 1 and data_before["inventory_ledger"][0][1] > 0
        # THE UPGRADE — the project's own path, as scripts/db_migrate.py runs it: create_tables + the grants
        for run in (1, 2):                                            # idempotent: the second run changes nothing
            create_tables(bind=owner, model=it.model)
            with owner.begin() as c:
                P.apply_grants(c, it.model)
            with owner.connect() as c:
                assert P.audit(c, it.model) == [] and rls.findings(c) == [], run
            assert snapshot() == data_before, f"run {run}: an existing row changed"
            # the ONLY intended change to a baseline table (2026-12-16, C10 1A): idempotency_keys gains the nullable
            # request_fingerprint and its binding trigger — everything else is identical
            cols, trigs = catalog()
            added_col = [r for r in cols if r[0] == "idempotency_keys" and r[1] == "request_fingerprint"]
            added_trig = [r for r in trigs if r[1] == "trg_idempotency_keys_financial_guard"]
            assert [r[3] for r in added_col] == [False] and len(added_trig) == 1, (run, added_col, added_trig)
            assert rows(it, "SELECT count(*) FROM idempotency_keys WHERE request_fingerprint IS NOT NULL") == [(0,)]
            assert ([r for r in cols if r not in added_col], [r for r in trigs if r not in added_trig]) \
                == catalog_before, f"run {run}: an existing table or trigger changed"
        with it.engine("commerce_app").connect() as c:
            assert P.runtime_self_check(c, append_only=it.model.append_only, guards=it.model.guards,
                                        migration_only=it.model.migration_only) == []
        assert {t: scalar(it, f"SELECT count(*) FROM {t}") for t in TABLES} == {t: 0 for t in TABLES}
        # the upgraded database works: the BASELINE order is paid, refunded, and its receipt issued
        with serving(it) as make_client, authority():
            client = make_client()
            paid = pay(client, w["manager_a"], w["a"], order["id"], order["total_cents"]).json()
            assert paid["financial"]["financial_state"] == "settled" and paid["receipt"]["shop_order_id"] == order["id"]
            correct(client, w["manager_a"], w["a"], order["id"], "refunds", {"amount_cents": 100, "reason": "synthetic"})
            opened = ok(client.post(f"{API}/orders", json={"listing_id": legacy},
                                    headers={**auth("up-legacy"), "Idempotency-Key": "up-open"}), 201)
            ok(client.post(f"{API}/orders/{opened['id']}/settle",
                           headers={**auth("up-legacy"), "Idempotency-Key": "up-settle"}))
        assert scalar(it, "SELECT count(*) FROM financial_records") == 3
        assert sorted(r[0] for r in rows(it, "SELECT receipt_kind FROM receipt_outbox")) == ["order", "shop_order"]
        assert rows(it, "SELECT action FROM commerce_financial_authority_in_force") == []     # withdrawn: deny
    finally:
        drop_database(it)
