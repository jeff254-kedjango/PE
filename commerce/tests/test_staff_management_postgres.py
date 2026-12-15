"""OD-29 / OD-30 (decided by the Project Owner, 8 December 2026) enforced by PostgreSQL itself — the REAL restricted
roles, direct SQL, a database provisioned exactly as production and installed by the migration path.

The fixture is that of tests/test_governance_isolation_postgres.py (``gov``): two businesses — alice's A with shops
A1 and A2, bob's B — a business-wide Manager of A (amgr), a Manager of shop A2 (gina), Staff of A1 (astf) and of A2
(astf2), a business-wide Manager and a Staff member of B. SYNTHETIC rows of a DISPOSABLE database: nothing here is
a real person, membership or invitation. Each statement is what a holder of the runtime credential (``commerce_app``)
with a member's VALID, database-verified context could type — the application's own checks are bypassed entirely.

  * a Manager invites, removes, deactivates and reactivates the STAFF of its own scope, as itself — and that is all:
    not in another shop, not business-wide for a shop Manager, not in another business, not a Manager (appointing
    and removing a Manager is the Owner's alone), not itself, not in somebody else's name, no duty profile outside
    the predefined set;
  * Staff write nothing of the kind, for themselves or for other Staff;
  * a deactivated membership opens nothing on the NEXT STATEMENT of an open transaction — governance rows AND the
    shop's operations (core/rls_operations.py derives its operators from the same memberships) — and is in force
    again, exactly as granted, when reactivated;
  * a membership is accepted only while its inviter still holds the authority to grant it;
  * the two owner-owned views expose the caller's own scopes only, behind a security barrier, and write nothing.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.commerce.core import rls, rls_governance
from PE.commerce.core.database import apply_row_security
from PE.ops.db import privileges as P

from .test_governance_isolation_postgres import (  # noqa: F401  (gov: the production-provisioned, seeded database)
    ALICE, AMGR, ASTF, ASTF2, BMGR, BOB, BSTF, CAROL, GINA, GOVERNANCE, PURPOSE_ROLES, _establish, _ids, gov,
)
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

_INVITE = ("INSERT INTO membership_invitations (id, business_id, shop_id, business_name, invitee_user_uuid, role, "
           "duty_profile, invited_by, expires_at) VALUES ({id}, {business}, {shop}, 'x', {invitee}, {role}, "
           "{profile}, {by}, now() + interval '1 day')")
_SUSPEND = "UPDATE memberships SET suspended_by = '{by}', suspended_at = now(), suspension_reason = 'x' WHERE id = '{id}'"
_REACTIVATE = ("UPDATE memberships SET suspended_by = NULL, suspended_at = NULL, suspension_reason = NULL "
               "WHERE id = '{id}'")
_REVOKE = "UPDATE memberships SET revoked_by = '{by}', revoked_at = now(), revocation_reason = 'x' WHERE id = '{id}'"


def _snapshot(gov):
    with gov.engine(None).connect() as c:
        return {t: c.execute(text(f"SELECT md5(string_agg(x::text, '|' ORDER BY x::text)) FROM {t} x")).scalar()
                for t in GOVERNANCE}


def _attempt(gov, who, *statements):
    """Run the statements as ``who`` on the runtime credential and ROLL BACK: the row counts."""
    with gov.engine("commerce_app").connect() as c:
        tx = c.begin()
        _establish(gov, c, who)
        counts = [c.execute(text(s)).rowcount for s in statements]
        tx.rollback()
        return counts


# ----------------------------- the two views -----------------------------

def test_od30_the_manager_scope_views_are_owner_owned_barriered_read_only_and_show_the_callers_own_scopes(gov):
    with gov.engine(None).connect() as c:
        views = {r[0]: (r[1], r[2]) for r in c.execute(text(
            "SELECT c.relname, pg_get_userbyid(c.relowner), c.reloptions::text FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'v' "
            "AND c.relname = ANY(:v)"), {"v": list(rls_governance.GOVERNANCE_VIEWS)})}
        assert views == {v: (gov.model.owner, "{security_barrier=true}") for v in rls_governance.GOVERNANCE_VIEWS}
        updatable = {r[0]: (r[1], r[2]) for r in c.execute(text(
            "SELECT table_name, is_updatable, is_insertable_into FROM information_schema.views "
            "WHERE table_schema = 'public' AND table_name = ANY(:v)"), {"v": list(rls_governance.GOVERNANCE_VIEWS)})}
        assert updatable == {v: ("NO", "NO") for v in rls_governance.GOVERNANCE_VIEWS}
        # OD-30 added no SECURITY DEFINER function to the schema (the guards and the views run on existing rights)
        assert c.execute(text(
            "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' AND p.prosecdef AND pg_get_userbyid(p.proowner) = :o"),
            {"o": gov.model.owner}).scalar() == 0
        assert rls.findings(c) == [] and P.audit(c, gov.model) == []
    expected = {None: set(), CAROL: set(), ALICE: set(), ASTF: set(), ASTF2: set(),
                AMGR: {("biz-A", None)}, GINA: {("biz-A", "shop-A2")}, BMGR: {("biz-B", None)}}
    for who, scopes in expected.items():
        with gov.engine("commerce_app").connect() as c:
            with c.begin():
                if who:
                    _establish(gov, c, who)
                got = {tuple(r) for r in c.execute(text("SELECT business_id, shop_id FROM commerce_manager_scopes"))}
                assert got == scopes, who
                # the barrier: a caller's own predicate is never evaluated on a row the view filters out — this one
                # would fail with a division by zero on ANY row of another Manager it was run against
                leak = c.execute(text(
                    "SELECT count(*) FROM commerce_manager_scopes WHERE 1 / (CASE WHEN business_id = :mine "
                    "THEN 1 ELSE 0 END) = 1"), {"mine": next(iter(scopes))[0] if scopes else "none"}).scalar()
                assert leak == len(scopes), who
                assert c.execute(text("SELECT count(*) FROM commerce_acceptable_invitations")).scalar() == 0
        for stmt in ("INSERT INTO commerce_manager_scopes (business_id, shop_id) VALUES ('biz-B', NULL)",
                     "UPDATE commerce_manager_scopes SET shop_id = NULL",
                     "DELETE FROM commerce_manager_scopes",
                     "DELETE FROM commerce_acceptable_invitations"):
            with gov.engine("commerce_app").connect() as c:
                with pytest.raises(DBAPIError) as exc:
                    with c.begin():
                        if who:
                            _establish(gov, c, who)
                        c.execute(text(stmt))
                assert exc.value.orig.pgcode in ("55000", "0A000", "42501"), (who, stmt, exc.value.orig.pgcode)
    # a purpose role has no tenant principal: the views are empty for it
    for base in PURPOSE_ROLES.values():
        with gov.engine(base).connect() as c:
            assert c.execute(text("SELECT count(*) FROM commerce_manager_scopes")).scalar() == 0, base
            assert c.execute(text("SELECT count(*) FROM commerce_acceptable_invitations")).scalar() == 0, base


# ----------------------------- what a Manager may do -----------------------------

def test_od30_a_manager_manages_the_staff_of_its_own_scope_with_the_runtime_credential(gov):
    """The counter-proof of the refusals below: each legitimate statement succeeds (and is rolled back)."""
    before = _snapshot(gov)
    # the Manager of shop A2: invites Staff into shop A2 as itself; withdraws that invitation; deactivates,
    # reactivates and removes the Staff member of shop A2
    assert _attempt(
        gov, GINA,
        _INVITE.format(id="'ok-g'", business="'biz-A'", shop="'shop-A2'", invitee="'mallory'", role="'staff'",
                       profile="'stock_assistant'", by="'gina-c8'"),
        "UPDATE membership_invitations SET state = 'revoked', revoked_by = 'gina-c8', revoked_at = now() "
        "WHERE id = 'ok-g'",
        _SUSPEND.format(by=GINA, id="m-astf2"), _REACTIVATE.format(id="m-astf2"),
        _SUSPEND.format(by=GINA, id="m-astf2"), _REVOKE.format(by=GINA, id="m-astf2")) == [1, 1, 1, 1, 1, 1]
    # the business-wide Manager: the Staff of every shop of the business, and business-wide Staff invitations
    assert _attempt(
        gov, AMGR,
        _INVITE.format(id="'ok-a'", business="'biz-A'", shop="NULL", invitee="'mallory'", role="'staff'",
                       profile="'cashier'", by="'amgr-c8'"),
        _INVITE.format(id="'ok-b'", business="'biz-A'", shop="'shop-A1'", invitee="'mallory'", role="'staff'",
                       profile="'cashier'", by="'amgr-c8'"),
        "UPDATE membership_invitations SET state = 'revoked', revoked_by = 'amgr-c8', revoked_at = now() "
        "WHERE id = 'inv-A-pending'",
        _SUSPEND.format(by=AMGR, id="m-astf"), _REVOKE.format(by=AMGR, id="m-astf2")) == [1, 1, 1, 1, 1]
    # the Owner: the same for Staff, and the removal of a Manager — its alone
    assert _attempt(gov, ALICE, _SUSPEND.format(by=ALICE, id="m-astf"), _REACTIVATE.format(id="m-astf"),
                    _REVOKE.format(by=ALICE, id="m-gina"), _REVOKE.format(by=ALICE, id="m-amgr")) == [1, 1, 1, 1]
    assert _snapshot(gov) == before


# ----------------------------- what nobody may do -----------------------------

OUT_OF_REACH = [
    # (name, who, statement) — the row is not the caller's to change: the statement touches 0 rows
    ("a-shop-manager-deactivates-staff-of-another-shop", GINA, _SUSPEND.format(by=GINA, id="m-astf")),
    ("a-shop-manager-removes-staff-of-another-shop", GINA, _REVOKE.format(by=GINA, id="m-astf")),
    ("a-shop-manager-deactivates-a-manager", GINA, _SUSPEND.format(by=GINA, id="m-amgr")),
    ("a-shop-manager-removes-a-manager", GINA, _REVOKE.format(by=GINA, id="m-amgr")),
    ("a-business-manager-removes-a-shop-manager", AMGR, _REVOKE.format(by=AMGR, id="m-gina")),
    ("a-business-manager-deactivates-a-shop-manager", AMGR, _SUSPEND.format(by=AMGR, id="m-gina")),
    ("a-manager-deactivates-itself", AMGR, _SUSPEND.format(by=AMGR, id="m-amgr")),
    ("a-manager-removes-itself", GINA, _REVOKE.format(by=GINA, id="m-gina")),
    ("a-manager-of-another-business-deactivates", BMGR, _SUSPEND.format(by=BMGR, id="m-astf2")),
    ("a-manager-of-another-business-removes", BMGR, _REVOKE.format(by=BMGR, id="m-astf2")),
    ("an-owner-of-another-business-deactivates", BOB, _SUSPEND.format(by=BOB, id="m-astf2")),
    ("staff-deactivate-a-colleague-of-the-same-business", ASTF, _SUSPEND.format(by=ASTF, id="m-astf2")),
    ("staff-remove-a-colleague", ASTF, _REVOKE.format(by=ASTF, id="m-astf2")),
    ("staff-deactivate-themselves", ASTF, _SUSPEND.format(by=ASTF, id="m-astf")),
    ("staff-remove-their-manager", ASTF2, _REVOKE.format(by=ASTF2, id="m-gina")),
    ("staff-of-another-business-deactivate", BSTF, _SUSPEND.format(by=BSTF, id="m-astf")),
    ("a-stranger-deactivates", CAROL, _SUSPEND.format(by=CAROL, id="m-astf")),
    ("a-shop-manager-withdraws-an-invitation-of-another-shop", GINA,
     "UPDATE membership_invitations SET state = 'revoked', revoked_by = 'gina-c8', revoked_at = now() "
     "WHERE id = 'inv-A-pending'"),
    ("a-manager-withdraws-an-invitation-of-another-business", AMGR,
     "UPDATE membership_invitations SET state = 'revoked', revoked_by = 'amgr-c8', revoked_at = now() "
     "WHERE id = 'inv-B-pending'"),
    ("staff-withdraw-an-invitation", ASTF,
     "UPDATE membership_invitations SET state = 'revoked', revoked_by = 'astf-c8', revoked_at = now() "
     "WHERE id = 'inv-A-pending'"),
]


@pytest.mark.parametrize("who,stmt", [(w, s) for _n, w, s in OUT_OF_REACH], ids=[n for n, _w, _s in OUT_OF_REACH])
def test_od30_a_change_outside_the_callers_scope_touches_no_row(gov, who, stmt):
    before = _snapshot(gov)
    assert _attempt(gov, who, stmt) == [0]
    assert _snapshot(gov) == before


REFUSED = [
    # (name, who, statement) — the database refuses the statement: a policy, a guard or a constraint
    ("a-manager-appoints-a-manager-in-its-own-shop", GINA, _INVITE.format(
        id="'forged'", business="'biz-A'", shop="'shop-A2'", invitee="'mallory'", role="'manager'", profile="NULL",
        by="'gina-c8'")),
    ("a-business-manager-appoints-a-business-manager", AMGR, _INVITE.format(
        id="'forged'", business="'biz-A'", shop="NULL", invitee="'mallory'", role="'manager'", profile="NULL",
        by="'amgr-c8'")),
    ("a-shop-manager-invites-business-wide", GINA, _INVITE.format(
        id="'forged'", business="'biz-A'", shop="NULL", invitee="'mallory'", role="'staff'", profile="'cashier'",
        by="'gina-c8'")),
    ("a-shop-manager-invites-into-another-shop", GINA, _INVITE.format(
        id="'forged'", business="'biz-A'", shop="'shop-A1'", invitee="'mallory'", role="'staff'",
        profile="'cashier'", by="'gina-c8'")),
    ("a-manager-invites-into-another-business", AMGR, _INVITE.format(
        id="'forged'", business="'biz-B'", shop="'shop-B1'", invitee="'mallory'", role="'staff'",
        profile="'cashier'", by="'amgr-c8'")),
    ("a-manager-invites-in-the-owners-name", GINA, _INVITE.format(
        id="'forged'", business="'biz-A'", shop="'shop-A2'", invitee="'mallory'", role="'staff'",
        profile="'cashier'", by="'alice-c8'")),
    ("a-manager-invites-itself", GINA, _INVITE.format(
        id="'forged'", business="'biz-A'", shop="'shop-A2'", invitee="'gina-c8'", role="'staff'",
        profile="'cashier'", by="'gina-c8'")),
    ("a-manager-assigns-a-profile-that-does-not-exist", GINA, _INVITE.format(
        id="'forged'", business="'biz-A'", shop="'shop-A2'", invitee="'mallory'", role="'staff'",
        profile="'supervisor'", by="'gina-c8'")),
    ("a-manager-assigns-staff-without-a-profile", GINA, _INVITE.format(
        id="'forged'", business="'biz-A'", shop="'shop-A2'", invitee="'mallory'", role="'staff'", profile="NULL",
        by="'gina-c8'")),
    ("staff-invite-a-colleague", ASTF2, _INVITE.format(
        id="'forged'", business="'biz-A'", shop="'shop-A2'", invitee="'mallory'", role="'staff'",
        profile="'cashier'", by="'astf2-c8'")),
    ("staff-invite-themselves-as-manager", ASTF2, _INVITE.format(
        id="'forged'", business="'biz-A'", shop="'shop-A2'", invitee="'mallory'", role="'manager'", profile="NULL",
        by="'astf2-c8'")),
    ("staff-invite-in-their-managers-name", ASTF2, _INVITE.format(
        id="'forged'", business="'biz-A'", shop="'shop-A2'", invitee="'mallory'", role="'staff'",
        profile="'cashier'", by="'gina-c8'")),
    # --- memberships: what was granted never changes; a deactivation is of Staff, by the person who does it ---
    ("a-manager-deactivates-in-the-owners-name", GINA, _SUSPEND.format(by=ALICE, id="m-astf2")),
    ("a-manager-removes-in-the-owners-name", GINA, _REVOKE.format(by=ALICE, id="m-astf2")),
    ("a-manager-changes-the-duty-profile-while-deactivating", GINA,
     "UPDATE memberships SET duty_profile = 'cashier', suspended_by = 'gina-c8', suspended_at = now() "
     "WHERE id = 'm-astf2'"),
    ("a-manager-promotes-its-staff-to-manager", GINA,
     "UPDATE memberships SET role = 'manager', duty_profile = NULL WHERE id = 'm-astf2'"),
    ("a-manager-moves-its-staff-to-the-whole-business", GINA,
     "UPDATE memberships SET shop_id = NULL WHERE id = 'm-astf2'"),
    ("a-manager-extends-its-staff", GINA,
     "UPDATE memberships SET ends_at = now() + interval '10 years' WHERE id = 'm-astf2'"),
    ("a-manager-rewrites-who-granted", GINA, "UPDATE memberships SET granted_by = 'gina-c8' WHERE id = 'm-astf2'"),
    ("a-manager-touches-a-row-without-changing-it", GINA, "UPDATE memberships SET id = id WHERE id = 'm-astf2'"),
    ("a-reason-without-a-deactivation", GINA,
     "UPDATE memberships SET suspension_reason = 'nothing happened' WHERE id = 'm-astf2'"),
    ("a-manager-deletes-its-staff", GINA, "DELETE FROM memberships WHERE id = 'm-astf2' RETURNING id"),
    ("the-owner-deactivates-a-manager", ALICE, _SUSPEND.format(by=ALICE, id="m-gina")),
    ("the-owner-deactivates-in-somebody-elses-name", ALICE, _SUSPEND.format(by=BOB, id="m-astf2")),
    ("a-revoked-membership-is-deactivated", ALICE, _SUSPEND.format(by=ALICE, id="m-frank")),
]


@pytest.mark.parametrize("who,stmt", [(w, s) for _n, w, s in REFUSED], ids=[n for n, _w, _s in REFUSED])
def test_od30_nobody_goes_beyond_the_decision_with_direct_sql(gov, who, stmt):
    before = _snapshot(gov)
    with gov.engine("commerce_app").connect() as c:
        tx = c.begin()
        _establish(gov, c, who)
        try:
            result = c.execute(text(stmt))
            touched = result.rowcount
        except DBAPIError as exc:
            assert exc.orig.pgcode in ("42501", "23514", "23505", "23503"), (exc.orig.pgcode, str(exc.orig))
            touched = None
        tx.rollback()
    assert touched in (None, 0), f"the database admitted it ({touched} row(s))"
    assert _snapshot(gov) == before
    with gov.engine(None).connect() as c:
        for table in GOVERNANCE:
            assert c.execute(text(f"SELECT count(*) FROM {table} WHERE id = 'forged'")).scalar() == 0


def test_od30_every_refusal_above_is_an_error_not_a_silent_zero_except_the_delete(gov):
    """Of the REFUSED statements only the DELETE is a 0-row statement (no policy admits a delete); every other one
    reaches a row the caller may see, and is refused by name."""
    for name, who, stmt in REFUSED:
        if name == "a-manager-deletes-its-staff":
            assert _attempt(gov, who, stmt) == [0]
            continue
        with gov.engine("commerce_app").connect() as c:
            with pytest.raises(DBAPIError) as exc:
                with c.begin():
                    _establish(gov, c, who)
                    c.execute(text(stmt))
            assert exc.value.orig.pgcode in ("42501", "23514"), (name, exc.value.orig.pgcode, str(exc.value.orig))


# ----------------------------- a deactivated membership is not in force -----------------------------

def test_od30_a_deactivated_staff_member_is_refused_on_the_next_statement_of_an_open_transaction(gov):
    """The Staff member's transaction is OPEN and its assertion valid throughout (its Weespas session is in force).
    Its Manager deactivates it on another connection: the very next statement reaches no membership-derived row —
    governance or shop operations — and a reactivation brings back exactly what it had."""
    with gov.engine("owner").begin() as c:                      # a customer's basket in shop A2 (SYNTHETIC)
        c.execute(text("INSERT INTO baskets (id, shop_id, business_id, customer_uuid, status) "
                       "VALUES ('basket-od30', 'shop-A2', 'biz-A', 'customer-od30', 'active')"))
    request = ("INSERT INTO permission_approvals (id, business_id, shop_id, permission, operation_ref, "
               "operation_digest, requested_by, requested_membership_id, expires_at) VALUES ('od30-late', 'biz-A', "
               "'shop-A2', 'catalogue.listing.update', 'op', 'od30', 'astf2-c8', 'm-astf2', now() + interval '1 hour')")
    decision = ("INSERT INTO permission_decisions (id, actor_user_uuid, actor_role, duty_profile, membership_id, "
                "business_id, shop_id, permission, outcome, effect, operation_ref) VALUES ('od30-late', 'astf2-c8', "
                "'staff', 'sales_assistant', 'm-astf2', 'biz-A', 'shop-A2', 'sales.order.read', 'denied', 'refused', "
                "'op')")

    def reach(conn):
        return (_ids(conn, "memberships"), _ids(conn, "baskets"),
                conn.execute(text("SELECT commerce_operates_shop('shop-A2')")).scalar())

    member_conn = gov.engine("commerce_app").connect()
    manager_conn = gov.engine("commerce_app").connect()
    try:
        tx = member_conn.begin()
        _establish(gov, member_conn, ASTF2)
        assert reach(member_conn) == ({"m-astf2"}, {"basket-od30"}, True)
        with manager_conn.begin():                              # its Manager, through the same runtime role
            _establish(gov, manager_conn, GINA)
            assert manager_conn.execute(text(_SUSPEND.format(by=GINA, id="m-astf2"))).rowcount == 1
        # same transaction, same connection, same (still valid) principal — the next statement:
        assert member_conn.execute(text("SELECT commerce_principal()")).scalar() == ASTF2
        assert reach(member_conn) == (set(), set(), False)
        for stmt in (request, decision):
            with pytest.raises(DBAPIError) as exc:
                with member_conn.begin_nested():
                    member_conn.execute(text(stmt))
            assert exc.value.orig.pgcode == "42501", stmt
        assert member_conn.execute(text(_REACTIVATE.format(id="m-astf2"))).rowcount == 0     # not by itself
        assert member_conn.execute(text("UPDATE baskets SET status = 'abandoned'")).rowcount == 0
        # … and its Manager and the Owner still see the deactivated membership (it is theirs to reactivate or remove)
        for who in (GINA, ALICE):
            with manager_conn.begin():
                _establish(gov, manager_conn, who)
                row = manager_conn.execute(text(
                    "SELECT suspended_by, suspended_at IS NOT NULL, revoked_at FROM memberships "
                    "WHERE id = 'm-astf2'")).one()
                assert tuple(row) == (GINA, True, None), who
        with manager_conn.begin():
            _establish(gov, manager_conn, GINA)
            assert manager_conn.execute(text(_REACTIVATE.format(id="m-astf2"))).rowcount == 1
        assert reach(member_conn) == ({"m-astf2"}, {"basket-od30"}, True)
        with member_conn.begin_nested():
            assert member_conn.execute(text(request)).rowcount == 1
        tx.rollback()
    finally:
        member_conn.close()
        manager_conn.close()
        with gov.engine(None).begin() as c:
            c.execute(text("DELETE FROM baskets WHERE id = 'basket-od30'"))
    with gov.engine(None).connect() as c:
        row = c.execute(text("SELECT role, duty_profile, shop_id, granted_by, suspended_at, suspended_by, "
                             "suspension_reason, revoked_at FROM memberships WHERE id = 'm-astf2'")).one()
        assert tuple(row) == ("staff", "sales_assistant", "shop-A2", ALICE, None, None, None, None)
        assert c.execute(text("SELECT count(*) FROM permission_approvals WHERE id = 'od30-late'")).scalar() == 0


def test_od30_a_removed_manager_manages_nobody_on_the_next_statement(gov):
    """Authority is derived, never held: the Owner removes the Manager while the Manager's transaction is open."""
    with gov.engine("owner").begin() as c:
        c.execute(text(
            "INSERT INTO membership_invitations (id, business_id, shop_id, business_name, invitee_user_uuid, role, "
            "invited_by, created_at, expires_at) VALUES ('inv-m-od30', 'biz-A', 'shop-A1', 'Biz A', 'kofi-od30', "
            "'manager', 'alice-c8', now(), now() + interval '1 day')"))
        c.execute(text(
            "INSERT INTO memberships (id, business_id, shop_id, user_uuid, role, invitation_id, granted_by) "
            "VALUES ('m-od30', 'biz-A', 'shop-A1', 'kofi-od30', 'manager', 'inv-m-od30', 'alice-c8')"))
        c.execute(text("UPDATE membership_invitations SET state = 'accepted', responded_at = now() "
                       "WHERE id = 'inv-m-od30'"))
    before = _snapshot(gov)
    manager_conn = gov.engine("commerce_app").connect()
    owner_conn = gov.engine("commerce_app").connect()
    try:
        tx = manager_conn.begin()
        _establish(gov, manager_conn, "kofi-od30")
        assert _ids(manager_conn, "memberships") == {"m-od30", "m-astf", "m-frank"}      # itself + the Staff of A1
        with owner_conn.begin():
            _establish(gov, owner_conn, ALICE)
            assert owner_conn.execute(text(_REVOKE.format(by=ALICE, id="m-od30"))).rowcount == 1
        after_removal = _snapshot(gov)
        assert manager_conn.execute(text("SELECT commerce_principal()")).scalar() == "kofi-od30"
        assert _ids(manager_conn, "memberships") == {"m-od30"}                           # its own history only
        assert manager_conn.execute(text("SELECT count(*) FROM commerce_manager_scopes")).scalar() == 0
        assert manager_conn.execute(text(_SUSPEND.format(by="kofi-od30", id="m-astf"))).rowcount == 0
        assert manager_conn.execute(text(_REVOKE.format(by="kofi-od30", id="m-astf"))).rowcount == 0
        with pytest.raises(DBAPIError) as exc:
            with manager_conn.begin_nested():
                manager_conn.execute(text(_INVITE.format(
                    id="'forged'", business="'biz-A'", shop="'shop-A1'", invitee="'mallory'", role="'staff'",
                    profile="'cashier'", by="'kofi-od30'")))
        assert exc.value.orig.pgcode == "42501"
        tx.rollback()
    finally:
        manager_conn.close()
        owner_conn.close()
    assert before != after_removal == _snapshot(gov)


# ----------------------------- acceptance: the inviter still holds the authority -----------------------------

def test_od30_a_membership_is_accepted_only_while_its_inviter_holds_the_authority_to_grant_it(gov):
    """Four invitations written by the migration credential (SYNTHETIC; the runtime role could not write three of
    them): Staff offered by a Manager in force and in scope — acceptable; Staff offered by the same Manager for a
    shop OUTSIDE its scope, a MANAGER role offered by a Manager, and Staff offered by somebody who is nobody in the
    business — each refused when the invited person tries to accept. Then the Manager is removed: its remaining
    invitation is no longer acceptable either."""
    accept = ("INSERT INTO memberships (id, business_id, shop_id, user_uuid, role, duty_profile, invitation_id, "
              "granted_by) SELECT :m, business_id, shop_id, invitee_user_uuid, role, duty_profile, id, invited_by "
              "FROM membership_invitations WHERE id = :i")
    offers = {  # id: (shop, invitee, role, profile, invited_by)
        "od30-ok": ("shop-A2", "lena-od30", "staff", "cashier", GINA),
        "od30-out-of-scope": ("shop-A1", "mina-od30", "staff", "cashier", GINA),
        "od30-manager-by-manager": ("shop-A1", "nora-od30", "manager", None, AMGR),
        "od30-by-nobody": ("shop-A2", "olga-od30", "staff", "cashier", CAROL),
    }
    with gov.engine("owner").begin() as c:
        for iid, (shop, invitee, role, profile, by) in offers.items():
            c.execute(text(
                "INSERT INTO membership_invitations (id, business_id, shop_id, business_name, invitee_user_uuid, "
                "role, duty_profile, invited_by, created_at, expires_at) VALUES (:i, 'biz-A', :s, 'Biz A', :u, :r, "
                ":p, :b, now(), now() + interval '1 day')"),
                {"i": iid, "s": shop, "u": invitee, "r": role, "p": profile, "b": by})
    try:
        def try_accept(iid):
            invitee = offers[iid][1]
            with gov.engine("commerce_app").connect() as c:
                tx = c.begin()
                _establish(gov, c, invitee)
                visible = {r[0] for r in c.execute(text("SELECT invitation_id FROM commerce_acceptable_invitations"))}
                try:
                    n = c.execute(text(accept), {"m": f"m-{iid}", "i": iid}).rowcount
                    return visible, n, None
                except DBAPIError as exc:
                    return visible, 0, (exc.orig.pgcode, str(exc.orig).splitlines()[0])
                finally:
                    tx.rollback()

        assert try_accept("od30-ok") == ({"od30-ok"}, 1, None)
        for iid in ("od30-out-of-scope", "od30-manager-by-manager", "od30-by-nobody"):
            visible, n, error = try_accept(iid)
            assert (visible, n) == (set(), 0) and error is not None, iid
            assert error[0] == "42501" and "no longer holds the authority" in error[1], (iid, error)
        # … and after a removal (a revocation is permanent, so on a second, disposable Manager — of shop A1)
        with gov.engine("owner").begin() as c:
            c.execute(text(
                "INSERT INTO membership_invitations (id, business_id, shop_id, business_name, invitee_user_uuid, "
                "role, invited_by, created_at, expires_at) VALUES ('inv-m-pia', 'biz-A', 'shop-A1', 'Biz A', "
                "'pia-od30', 'manager', 'alice-c8', now(), now() + interval '1 day')"))
            c.execute(text(
                "INSERT INTO memberships (id, business_id, shop_id, user_uuid, role, invitation_id, granted_by) "
                "VALUES ('m-pia', 'biz-A', 'shop-A1', 'pia-od30', 'manager', 'inv-m-pia', 'alice-c8')"))
            c.execute(text("UPDATE membership_invitations SET state = 'accepted', responded_at = now() "
                           "WHERE id = 'inv-m-pia'"))
        with gov.engine("commerce_app").begin() as c:                  # … invites Staff into its shop, as itself
            _establish(gov, c, "pia-od30")
            c.execute(text(_INVITE.format(id="'od30-by-pia'", business="'biz-A'", shop="'shop-A1'",
                                          invitee="'quin-od30'", role="'staff'", profile="'cashier'",
                                          by="'pia-od30'")))
        offers["od30-by-pia"] = ("shop-A1", "quin-od30", "staff", "cashier", "pia-od30")
        assert try_accept("od30-by-pia") == ({"od30-by-pia"}, 1, None)
        with gov.engine("commerce_app").begin() as c:                  # the Owner removes that Manager
            _establish(gov, c, ALICE)
            assert c.execute(text(_REVOKE.format(by=ALICE, id="m-pia"))).rowcount == 1
        visible, n, error = try_accept("od30-by-pia")
        assert (visible, n) == (set(), 0) and error[0] == "42501", error
    finally:
        with gov.engine("owner").begin() as c:                         # close the SYNTHETIC offers (never deleted)
            c.execute(text("UPDATE membership_invitations SET state = 'revoked', revoked_by = 'alice-c8', "
                           "revoked_at = now(), revocation_reason = 'test fixture closed' "
                           "WHERE id LIKE 'od30-%' AND state = 'pending'"))


# ----------------------------- readiness -----------------------------

@pytest.mark.parametrize("change,expect", [
    ("DROP POLICY pe_manager_staff_update ON memberships",
     "row security policy pe_manager_staff_update on memberships is missing"),
    ("DROP POLICY pe_manager_staff_insert ON membership_invitations",
     "row security policy pe_manager_staff_insert on membership_invitations is missing"),
    ("DROP POLICY pe_manager_staff_revoke ON membership_invitations",
     "row security policy pe_manager_staff_revoke on membership_invitations is missing"),
    ("DROP VIEW commerce_manager_scopes CASCADE", "row security policy pe_member_select on memberships is missing"),
], ids=["manager-update-policy", "manager-insert-policy", "manager-revoke-policy", "the-scope-view"])
def test_od30_start_up_refuses_a_database_missing_a_staff_management_protection_and_the_migration_repairs_it(
        gov, change, expect):
    from PE.commerce.core.database import create_tables
    from PE.commerce.core.schema_check import DatabaseNotReady, verify_database
    with gov.engine("owner").begin() as c:
        c.execute(text(change))
    try:
        with pytest.raises(DatabaseNotReady) as exc:
            verify_database(gov.engine("commerce_app"))
        assert expect in exc.value.findings, exc.value.findings
    finally:
        create_tables(bind=gov.engine("owner"), model=gov.model)        # the migration path repairs it (idempotent)
        with gov.engine("owner").begin() as c:
            P.apply_grants(c, gov.model)
    verify_database(gov.engine("commerce_app"))
    assert apply_row_security(gov.engine("owner"), gov.model)["policy_sets_replaced"] == 0
    with gov.engine("owner").connect() as c:
        assert rls.findings(c) == [] and P.audit(c, gov.model) == []
    assert _attempt(gov, GINA, _SUSPEND.format(by=GINA, id="m-astf2")) == [1]
    assert _attempt(gov, GINA, _SUSPEND.format(by=GINA, id="m-astf")) == [0]
