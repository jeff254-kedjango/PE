"""M10 / WP-C10 — AC-C10-3: temporary financial delegation.

  * a delegation used 1 s after its expiry, or after its revocation, is refused WHILE THE STAFF SESSION IS LIVE (the
    same token keeps working for everything else) — with a controllable clock;
  * every use within the window links to its financial record (``delegation_id``; listed as the grant's ``uses``);
  * a grant wider than the granting Manager's authority, or an onward grant, is refused; Staff never grant; the
    Owner (read-only on finances) never grants;
  * OD-31 (caps, limits, shifts, extra approvals): the mechanism is OFF in production — a grant carrying a limit is
    refused, no value exists; switched on FOR A TEST, a Manager's own limits bind each use.

Production policy first (default deny: no financial authority is approved, so no Manager can grant at all); then the
engine under TEST-ONLY financial authorities (tests/finance_support.py — not policy). Synthetic fixtures. SQLite and
PostgreSQL (restricted runtime role, production row-level security).
"""
from datetime import timedelta

import pytest

from PE.commerce.core import financial_authority as fa
from PE.commerce.core.config import settings
from PE.commerce.main import app
from PE.commerce.models.finance import FinancialDelegation, FinancialRecord

from .finance_support import CASH, REFUND, REVERSAL, TEST_AUTHORITY, authority, build, clock, correct, delegate, pay
from .finance_support import place, revoke
from .governance_support import API, auth
from .operations_support import detail_code, key, ok, ops_client


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def w(client):
    return build(client)


def _live_session(client, who, shop_id) -> dict:
    """The Staff member's session is LIVE: the same token is accepted by a route that needs no financial authority."""
    return ok(client.get(f"{API}/shops/{shop_id}/financial-authority", headers=auth(who)))


def _membership_id(client, w, person) -> str:
    members = ok(client.get(f"{API}/businesses/{w['business_id']}/members", headers=auth(w["owner"])))["members"]
    return next(m["membership_id"] for m in members if m["user_uuid"] == person)


def test_production_policy_no_delegation_can_be_granted(client, w, db_session):
    assert fa.current(db_session) is None
    for who, code in ((w["manager_a"], "permission-denied"), (w["manager"], "permission-denied"),
                      (w["owner"], "permission-denied"), (w["cashier"], "permission-denied")):
        r = delegate(client, who, w["a"], w["cashier"] if who != w["cashier"] else w["staff_a"], [CASH], expect=403)
        assert detail_code(r) == code, (who, r.text)
    assert db_session.query(FinancialDelegation).count() == 0
    db_session.rollback()
    mine = _live_session(client, w["cashier"], w["a"])
    assert set(mine["permissions"].values()) == {"denied"} and mine["delegations"] == []
    assert mine["policy"] == fa.POLICY_DEFAULT_DENY and mine["limits_enabled"] is False
    assert mine["delegable"] == []                         # default deny: nothing is lendable, for anybody


def test_ac_c10_3_a_delegation_is_refused_one_second_after_expiry_inside_a_live_session(client, w, db_session):
    first, second = place(client, w), place(client, w, customer=w["customer2"])
    with authority(), clock() as c:
        grant = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH, REFUND], seconds=600).json()
        assert grant["state"] == "active" and grant["actions"] == [CASH, REFUND] and grant["granted_by"] == w["manager_a"]
        assert grant["reason"] == "synthetic till duty" and grant["classification"] == "confidential"
        c.advance(seconds=599)                                            # one second BEFORE the expiry: usable
        used = pay(client, w["cashier"], w["a"], first["id"], first["total_cents"]).json()
        assert used["record"]["delegation_id"] == grant["id"] and used["record"]["actor_role"] == "staff"
        assert used["record"]["actor_user_uuid"] == w["cashier"] and used["settlement"]["delegation_id"] == grant["id"]
        c.advance(seconds=2)                                              # one second AFTER the expiry
        r = pay(client, w["cashier"], w["a"], second["id"], second["total_cents"], expect=403)
        assert detail_code(r) == "delegation-expired" and r.json()["detail"]["permission"] == CASH
        r = correct(client, w["cashier"], w["a"], first["id"], "refunds", {"amount_cents": 1, "reason": "after expiry"},
                    expect=403)
        assert detail_code(r) == "delegation-expired"
        # the session is live: the same person, the same token, still a member — only the delegation ended
        mine = _live_session(client, w["cashier"], w["a"])
        assert mine["role"] == "staff" and mine["permissions"][CASH] == "denied"
        assert mine["reasons"][CASH] == "delegation-expired" and mine["delegations"][0]["state"] == "expired"
        # nothing was written after the expiry; an expired delegation cannot be revoked or revived
        assert revoke(client, w["manager_a"], w["a"], grant["id"], expect=409).json()["detail"]["code"] == \
            "delegation-expired"
    assert db_session.query(FinancialRecord).filter_by(shop_order_id=second["id"]).count() == 0
    db_session.rollback()


def test_ac_c10_3_a_revoked_delegation_is_refused_on_the_next_request_of_a_live_session(client, w, db_session):
    orders = [place(client, w, customer=f"c10-buyer-{i}") for i in range(3)]
    with authority():
        grant = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH]).json()
        pay(client, w["cashier"], w["a"], orders[0]["id"], orders[0]["total_cents"])
        # Staff cannot revoke (nor can the recipient end it itself); the granting Manager does: who, when, why
        assert revoke(client, w["cashier"], w["a"], grant["id"], expect=403).status_code == 403
        revoked = revoke(client, w["manager_a"], w["a"], grant["id"], reason="synthetic: shift ended early").json()
        assert revoked["state"] == "revoked" and revoked["revocation"]["revoked_by"] == w["manager_a"]
        assert revoked["revocation"]["revoked_role"] == "manager" and revoked["revocation"]["revoked_at"]
        assert revoked["revocation"]["reason"] == "synthetic: shift ended early"
        # the very next request of the SAME live session is refused
        r = pay(client, w["cashier"], w["a"], orders[1]["id"], orders[1]["total_cents"], expect=403)
        assert detail_code(r) == "delegation-revoked"
        assert _live_session(client, w["cashier"], w["a"])["reasons"][CASH] == "delegation-revoked"
        assert detail_code(revoke(client, w["manager_a"], w["a"], grant["id"], expect=409)) == \
            "delegation-already-revoked"
        # the Owner may revoke too (ending authority is not a financial write); a new grant works again
        again = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH]).json()
        pay(client, w["cashier"], w["a"], orders[1]["id"], orders[1]["total_cents"])
        by_owner = revoke(client, w["owner"], w["a"], again["id"]).json()
        assert by_owner["revocation"]["revoked_role"] == "owner"
        assert detail_code(pay(client, w["cashier"], w["a"], orders[2]["id"], orders[2]["total_cents"], expect=403)) \
            == "delegation-revoked"
        # every use of a grant is linked to its record — read by the Owner, the Manager and the recipient
        for who in (w["owner"], w["manager_a"]):
            detail = ok(client.get(f"{API}/shops/{w['a']}/financial-delegations/{grant['id']}", headers=auth(who)))
            assert [(u["shop_order_id"], u["record_type"]) for u in detail["uses"]] == [
                (orders[0]["id"], "payment"), (orders[0]["id"], "settlement")]
        mine = ok(client.get(f"{API}/me/financial-delegations", headers=auth(w["cashier"])))["items"]
        assert {d["id"]: len(d["uses"]) for d in mine} == {grant["id"]: 2, again["id"]: 2}
        listed = ok(client.get(f"{API}/shops/{w['a']}/financial-delegations?state=revoked", headers=auth(w["owner"])))
        assert {d["id"] for d in listed["items"]} == {grant["id"], again["id"]}
        # Staff do not read the shop's delegations (their own: /me)
        assert client.get(f"{API}/shops/{w['a']}/financial-delegations", headers=auth(w["cashier"])).status_code == 403
    rows = db_session.query(FinancialRecord).filter(FinancialRecord.delegation_id.isnot(None)).all()
    assert len(rows) == 4 and {r.actor_user_uuid for r in rows} == {w["cashier"]}
    assert db_session.query(FinancialRecord).filter_by(shop_order_id=orders[2]["id"]).count() == 0
    db_session.rollback()


def test_ac_c10_3_a_grant_wider_than_the_managers_authority_or_an_onward_grant_is_refused(client, w, db_session):
    order = place(client, w)
    narrow = {"approval_reference": "TEST-ONLY narrow authority — not policy",
              "manager": {CASH: "allowed", REFUND: "allowed", fa.GRANT: "allowed"}, "delegable": [CASH]}
    with authority(narrow):
        # the authority answer names exactly what a Manager may lend — and nothing for Staff or the Owner
        assert _live_session(client, w["manager_a"], w["a"])["delegable"] == [CASH]
        assert _live_session(client, w["cashier"], w["a"])["delegable"] == []
        assert _live_session(client, w["owner"], w["a"])["delegable"] == []
        # an action the Manager does not hold at all, and one it holds but may not lend
        for action in (REVERSAL, REFUND):
            r = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH, action], expect=403)
            assert detail_code(r) == "delegation-wider-than-authority" and r.json()["detail"]["action"] == action
        # onward delegation: the delegation keys can never be lent
        for action in (fa.GRANT, fa.REVOKE, fa.READ):
            r = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH, action], expect=403)
            assert detail_code(r) == "onward-delegation-refused"
        r = delegate(client, w["manager_a"], w["a"], w["cashier"], ["catalogue.listing.update"], expect=422)
        assert detail_code(r) == "action-unknown"
        # the scope: a Manager of branch A grants nothing in branch B (the uniform 404), nor to somebody who is
        # not Staff of this shop — a Manager, the Owner, an outsider, itself
        assert delegate(client, w["manager_a"], w["b"], w["cashier"], [CASH], expect=404).status_code == 404
        for recipient in (w["manager"], w["owner"], w["outsider"], w["manager_a"], w["manager_b"]):
            r = delegate(client, w["manager_a"], w["a"], recipient, [CASH], expect=422)
            assert detail_code(r) == "recipient-not-staff", recipient
        # a window that is not one; a reason is mandatory
        assert delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH], seconds=-5, expect=422).status_code == 422
        assert delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH], reason=" ", expect=422).status_code == 422
        grant = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH]).json()
        # Staff never grant — a delegate included (no onward delegation); the Owner never grants
        for who in (w["cashier"], w["staff_a"], w["owner"]):
            r = delegate(client, who, w["a"], w["staff_a"] if who != w["staff_a"] else w["cashier"], [CASH], expect=403)
            assert detail_code(r) == "permission-denied", who
        # the delegate holds exactly what was lent: cash, in this shop — not a refund, not branch B
        paid = pay(client, w["cashier"], w["a"], order["id"], order["total_cents"]).json()
        assert paid["record"]["delegation_id"] == grant["id"]
        r = correct(client, w["cashier"], w["a"], order["id"], "refunds", {"amount_cents": 1, "reason": "not lent"},
                    expect=403)
        assert detail_code(r) == "delegation-required"
        assert pay(client, w["cashier"], w["b"], order["id"], order["total_cents"], expect=404).status_code == 404
        # a colleague without a delegation is refused
        other = place(client, w, customer=w["customer2"])
        assert detail_code(pay(client, w["staff_a"], w["a"], other["id"], other["total_cents"], expect=403)) == \
            "delegation-required"
    # NEVER WIDER, AT USE TIME EITHER: lent under a full authority, then the Manager's authority is narrowed
    with authority():
        wide = delegate(client, w["manager_a"], w["a"], w["cashier"], [REFUND]).json()
        ok_now = correct(client, w["cashier"], w["a"], order["id"], "refunds", {"amount_cents": 100, "reason": "lent"})
        assert ok_now.json()["record"]["delegation_id"] == wide["id"]
    with authority(narrow):
        r = correct(client, w["cashier"], w["a"], order["id"], "refunds", {"amount_cents": 100, "reason": "no longer"},
                    expect=403)
        assert detail_code(r) == "delegation-wider-than-authority"
    assert db_session.query(FinancialDelegation).count() == 2
    db_session.rollback()


def test_a_delegation_dies_with_either_membership_and_does_not_start_early(client, w, db_session):
    orders = [place(client, w, customer=f"c10-buyer-{i}") for i in range(4)]
    with authority():
        later = (fa.now() + timedelta(seconds=300)).isoformat()
        scheduled = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH], seconds=900, starts_at=later).json()
        assert scheduled["state"] == "scheduled"
        r = pay(client, w["cashier"], w["a"], orders[0]["id"], orders[0]["total_cents"], expect=403)
        assert detail_code(r) == "delegation-not-started"
        assert _live_session(client, w["cashier"], w["a"])["reasons"][CASH] == "delegation-not-started"
        delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH])          # one that has started
        pay(client, w["cashier"], w["a"], orders[0]["id"], orders[0]["total_cents"])
        # the recipient is deactivated (OD-30): not a member in force — the uniform 404; reactivated: usable again
        staff_membership = _membership_id(client, w, w["cashier"])
        ok(client.post(f"{API}/businesses/{w['business_id']}/members/{staff_membership}/deactivate",
                       json={"reason": "synthetic"}, headers=auth(w["owner"])))
        assert pay(client, w["cashier"], w["a"], orders[1]["id"], orders[1]["total_cents"], expect=404).status_code == 404
        ok(client.post(f"{API}/businesses/{w['business_id']}/members/{staff_membership}/reactivate",
                       json={"reason": "synthetic"}, headers=auth(w["owner"])))
        pay(client, w["cashier"], w["a"], orders[1]["id"], orders[1]["total_cents"])
        # the GRANTING Manager is removed by the Owner: what it lent lends nothing any more
        ok(client.post(f"{API}/businesses/{w['business_id']}/members/{_membership_id(client, w, w['manager_a'])}/revoke",
                       json={"reason": "synthetic"}, headers=auth(w["owner"])))
        r = pay(client, w["cashier"], w["a"], orders[2]["id"], orders[2]["total_cents"], expect=403)
        assert detail_code(r) == "delegation-granter-ended"
        # a grant of the business-wide Manager is unaffected
        delegate(client, w["manager"], w["a"], w["cashier"], [CASH])
        pay(client, w["cashier"], w["a"], orders[2]["id"], orders[2]["total_cents"])
    assert db_session.query(FinancialRecord).filter_by(shop_order_id=orders[3]["id"]).count() == 0
    db_session.rollback()


# ----------------------------- OD-31: the mechanism, off -----------------------------

def test_od_31_limits_are_off_in_production_and_a_grant_carrying_one_is_refused(client, w, db_session):
    assert settings.financial_delegation_limits_enabled is False
    with authority():
        for limits in ({"max_amount_cents_per_use": 1000}, {"max_uses": 1}, {"requires_approval": True},
                       {"shift": {"weekdays": [0], "from": "08:00", "to": "17:00"}}):
            r = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH], limits=limits, expect=422)
            assert detail_code(r) == "limits-not-enabled", limits
        plain = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH]).json()
        assert plain["limits"] is None
    assert db_session.query(FinancialDelegation).filter(FinancialDelegation.limits.isnot(None)).count() == 0
    db_session.rollback()
    # no value is configured anywhere: the settings hold a switch and nothing else
    assert [n for n in type(settings).model_fields if "delegation" in n] == ["financial_delegation_limits_enabled"]


def test_od_31_the_mechanism_binds_each_use_when_a_test_switches_it_on(client, w, db_session, monkeypatch):
    """TEST-ONLY values (synthetic): they prove the mechanism, they are nobody's policy."""
    monkeypatch.setattr(settings, "financial_delegation_limits_enabled", True)
    orders = [place(client, w, customer=f"c10-buyer-{i}", quantity=q) for i, q in enumerate((1, 1, 1, 3))]
    with authority():
        r = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH], limits={"max_spend": 1}, expect=422)
        assert detail_code(r) == "limits-invalid"
        grant = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH],
                         limits={"max_amount_cents_per_use": 5000, "max_uses": 2}).json()
        assert grant["limits"] == {"max_amount_cents_per_use": 5000, "max_uses": 2}
        r = pay(client, w["cashier"], w["a"], orders[3]["id"], orders[3]["total_cents"], expect=403)     # 7500 > 5000
        assert detail_code(r) == "delegation-limit-exceeded" and r.json()["detail"]["limit"] == "max_amount_cents_per_use"
        pay(client, w["cashier"], w["a"], orders[0]["id"], orders[0]["total_cents"])
        pay(client, w["cashier"], w["a"], orders[1]["id"], orders[1]["total_cents"])
        r = pay(client, w["cashier"], w["a"], orders[2]["id"], orders[2]["total_cents"], expect=403)
        assert r.json()["detail"]["limit"] == "max_uses"
        revoke(client, w["manager_a"], w["a"], grant["id"])
        # an extra approval: the EXISTING in-app approval engine, bound to this exact operation
        delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH], limits={"requires_approval": True})
        k = key()
        r = pay(client, w["cashier"], w["a"], orders[2]["id"], orders[2]["total_cents"], headers=k, expect=403)
        assert detail_code(r) == "approval-required"
        approval_id = r.json()["detail"]["approval_id"]
        ok(client.post(f"{API}/shops/{w['a']}/approvals/{approval_id}/decide", json={"decision": "approve"},
                       headers=auth(w["manager_a"])))
        done = pay(client, w["cashier"], w["a"], orders[2]["id"], orders[2]["total_cents"],
                   headers={**k, "X-PE-Approval-Id": approval_id}).json()
        assert done["record"]["actor_user_uuid"] == w["cashier"] and done["record"]["delegation_id"]
    assert db_session.query(FinancialRecord).filter_by(shop_order_id=orders[3]["id"]).count() == 0
    db_session.rollback()
    assert TEST_AUTHORITY["note"].startswith("TEST-ONLY")
