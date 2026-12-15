"""OD-29 / OD-30 (decided by the Project Owner, 8 December 2026) — who manages whom, through the API with real tokens.

Runs on SQLite and, in the second pass of ``ci/test-backend.sh commerce``, on PostgreSQL as the restricted runtime
role under the production row-level security (every request binds its own verified principal). SYNTHETIC fixtures
only: the persons, businesses and shops below exist in the test database of one test and nowhere else.

  OD-30  The Owner has exclusive authority to appoint and remove Managers. A Manager invites, deactivates, removes
         and assigns approved duty profiles to Staff WITHIN ITS AUTHORISED SCOPE: the whole business for a
         business-wide membership, its ONE shop otherwise. A Manager cannot appoint or remove another Manager and
         cannot grant authority beyond its own permissions and scope.
  OD-29  Predefined, Owner-approved duty profiles; default deny; Staff grant nothing — not to themselves, not to
         other Staff. The CONTENT of each profile is not evidenced by an Owner-approved record: every bundle is
         empty in production, and nothing here fills one (the one test that needs a non-empty bundle applies a
         synthetic, test-only grid and removes it).
"""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.commerce.core import permissions as perms
from PE.commerce.main import app
from PE.commerce.models.governance import Membership, MembershipInvitation

from .governance_support import API, accept, auth, business, code, invite, make_client, member, shop

OWNER, MGR, MGR2, BMGR = "sm-owner", "sm-manager-shop1", "sm-manager-shop2", "sm-manager-business"
S1, S2, SB, NEW, OTHER = "sm-staff-shop1", "sm-staff-shop2", "sm-staff-business", "sm-new-person", "sm-other-person"
X_OWNER, X_STAFF = "sm-other-owner", "sm-other-staff"


@pytest.fixture
def client(db_session):
    yield make_client(db_session)
    app.dependency_overrides.clear()
    perms.apply_grid(None)


@pytest.fixture
def world(client):
    """Business A: two shops; a Manager of shop 1, a Manager of shop 2, a business-wide Manager; one Staff member in
    each shop and one business-wide — all granted by the Owner. Business X: another Owner, one shop, one Staff."""
    a = business(client, OWNER, "Staff Management Traders")
    s1 = shop(client, OWNER, "SM One", a["business_id"])["id"]
    s2 = shop(client, OWNER, "SM Two", a["business_id"], lat=-1.30)["id"]
    w = {"business_id": a["business_id"], "shop1": s1, "shop2": s2, "base": f"{API}/businesses/{a['business_id']}"}
    w[MGR] = member(client, OWNER, w["business_id"], MGR, "manager", shop_id=s1)["membership_id"]
    w[MGR2] = member(client, OWNER, w["business_id"], MGR2, "manager", shop_id=s2)["membership_id"]
    w[BMGR] = member(client, OWNER, w["business_id"], BMGR, "manager")["membership_id"]
    w[S1] = member(client, OWNER, w["business_id"], S1, "staff", duty_profile="cashier", shop_id=s1)["membership_id"]
    w[S2] = member(client, OWNER, w["business_id"], S2, "staff", duty_profile="stock_assistant",
                   shop_id=s2)["membership_id"]
    w[SB] = member(client, OWNER, w["business_id"], SB, "staff", duty_profile="sales_assistant")["membership_id"]
    x = business(client, X_OWNER, "Another Business")
    w["x_business_id"] = x["business_id"]
    w["x_shop"] = shop(client, X_OWNER, "X One", x["business_id"], lat=-1.31)["id"]
    w[X_STAFF] = member(client, X_OWNER, x["business_id"], X_STAFF, "staff", duty_profile="cashier",
                        shop_id=w["x_shop"])["membership_id"]
    return w


def _post(client, who, url, json=None):
    return client.post(url, json=json if json is not None else {}, headers=auth(who))


def _decisions(client, w, who=OWNER, **params):
    r = client.get(f"{w['base']}/permission-decisions", params={"limit": 500, **params}, headers=auth(who))
    assert r.status_code == 200, r.text
    return list(reversed(r.json()["decisions"]))


def _state(client, w, membership_id):
    members = client.get(f"{w['base']}/members", params={"include_ended": "true"}, headers=auth(OWNER)).json()["members"]
    return next(m["state"] for m in members if m["membership_id"] == membership_id)


# ----------------------------- the permission model -----------------------------

def test_od30_the_outcomes_in_force_owner_manager_staff():
    """governance = the Owner alone (everything that names a Manager, the audit log, the business record);
    staff_management = the Owner and a Manager; Staff: nothing of either — for every duty profile."""
    manager_only_for_owner = {"staff.manager.appoint", "staff.manager.remove", "staff.audit.read"}
    staff_management = {"staff.member.read", "staff.invitation.read", "staff.invitation.create",
                        "staff.invitation.revoke", "staff.member.remove", "staff.member.deactivate",
                        "staff.staff.assign", "staff.staff.remove", "staff.staff.deactivate",
                        "staff.staff.reactivate"}
    assert {p.key for p in perms.CATALOGUE if p.kind == perms.STAFF_MANAGEMENT} == staff_management
    for key in manager_only_for_owner | staff_management:
        assert perms.evaluate(key, perms.OWNER) == perms.ALLOWED, key
        for profile in perms.DUTY_PROFILES:
            assert perms.evaluate(key, perms.STAFF, profile) == perms.DENIED, (key, profile)
    assert {k for k in manager_only_for_owner if perms.evaluate(k, perms.MANAGER) != perms.DENIED} == set()
    assert {k for k in staff_management if perms.evaluate(k, perms.MANAGER) != perms.ALLOWED} == set()


def test_od30_no_grid_can_change_who_manages_whom():
    """The Owner's rules are fixed: a grid — even one carrying an approval reference — that touches a governance or
    a staff-management permission is refused, for a Manager and for every duty profile."""
    for key, subject in (("staff.manager.appoint", "manager"), ("staff.manager.remove", "manager"),
                         ("staff.staff.assign", "staff:cashier"), ("staff.staff.remove", "staff:sales_assistant"),
                         ("staff.staff.deactivate", "staff:cashier"), ("staff.invitation.create", "staff:cashier"),
                         ("staff.staff.assign", "manager")):
        with pytest.raises(perms.GridError, match="its outcome is fixed"):
            perms.validate_grid({"approval_reference": "SYNTHETIC TEST", "grid": {key: {subject: "allowed"}}})


def test_od29_the_duty_profiles_are_the_predefined_set_and_every_bundle_is_empty_in_production():
    """Default deny: with no Owner-approved record of their content, the six predefined profiles hold nothing but
    the member basics; no per-person permission exists (the planned key has no route)."""
    assert set(perms.DUTY_PROFILES) == {"sales_assistant", "cashier", "stock_assistant", "catalogue_assistant",
                                        "customer_assistant", "fulfilment_assistant"}
    assert perms.grid_in_force() is None
    assert perms.PROFILE_BUNDLES == {name: frozenset() for name in perms.DUTY_PROFILES}
    for profile in perms.DUTY_PROFILES:
        allowed = {k for k, v in perms.outcomes_for(perms.STAFF, profile, include_planned=True).items()
                   if v != perms.DENIED}
        assert allowed == {p.key for p in perms.CATALOGUE if p.kind == perms.MEMBER}, profile
    assert perms.PERMISSIONS["staff.permission.change"].planned            # not in use: no individual permissions


# ----------------------------- a Manager, within its scope -----------------------------

def test_od30_a_shop_manager_invites_staff_with_an_approved_profile_in_its_own_shop(client, world):
    r = _post(client, MGR, f"{world['base']}/invitations",
              {"invitee_user_uuid": NEW, "role": "staff", "duty_profile": "fulfilment_assistant",
               "shop_id": world["shop1"]})
    assert r.status_code == 201, r.text
    inv = r.json()
    assert (inv["role"], inv["duty_profile"], inv["shop_id"], inv["invited_by"], inv["state"]) == (
        "staff", "fulfilment_assistant", world["shop1"], MGR, "pending")
    m = accept(client, NEW, inv["invitation_id"])
    assert (m["role"], m["duty_profile"], m["shop_id"], m["granted_by"], m["state"]) == (
        "staff", "fulfilment_assistant", world["shop1"], MGR, "active")
    # the new Staff member holds its shop, and only the member basics there (every bundle is empty)
    mine = client.get(f"{API}/shops/{world['shop1']}/permissions/mine", headers=auth(NEW)).json()
    assert mine["role"] == "staff" and mine["duty_profile"] == "fulfilment_assistant"
    assert {k for k, v in mine["permissions"].items() if v != "denied"} == {
        p.key for p in perms.CATALOGUE if p.kind == perms.MEMBER and not p.planned}
    assert client.get(f"{API}/shops/{world['shop2']}/permissions/mine", headers=auth(NEW)).status_code == 404
    # attributed to the Manager, under its own membership, in its shop
    d = [x for x in _decisions(client, world) if x["actor_user_uuid"] == MGR]
    assert [(x["permission"], x["effect"], x["outcome"], x["actor_role"], x["membership_id"], x["shop_id"])
            for x in d] == [("staff.staff.assign", "performed", "allowed", "manager", world[MGR], world["shop1"])]
    assert NEW in d[0]["detail"] and "fulfilment_assistant" in d[0]["detail"]


def test_od30_a_manager_reads_the_staff_and_staff_invitations_of_its_scope_only(client, world):
    pending1 = invite(client, OWNER, world["business_id"], NEW, "staff", duty_profile="cashier",
                      shop_id=world["shop1"])
    invite(client, OWNER, world["business_id"], OTHER, "staff", duty_profile="cashier", shop_id=world["shop2"])
    invite(client, OWNER, world["business_id"], "sm-future-manager", "manager", shop_id=None, expect=409)  # one per scope

    def members(who):
        r = client.get(f"{world['base']}/members", headers=auth(who))
        assert r.status_code == 200, r.text
        return {(m["user_uuid"], m["role"]) for m in r.json()["members"]}

    def invitations(who):
        r = client.get(f"{world['base']}/invitations", params={"state": "pending"}, headers=auth(who))
        assert r.status_code == 200, r.text
        return {i["invitee_user_uuid"] for i in r.json()["invitations"]}

    assert members(MGR) == {(S1, "staff")}                               # its shop: no Manager, no Owner record
    assert members(MGR2) == {(S2, "staff")}
    assert members(BMGR) == {(S1, "staff"), (S2, "staff"), (SB, "staff")}
    assert members(OWNER) == {(OWNER, "owner"), (MGR, "manager"), (MGR2, "manager"), (BMGR, "manager"),
                              (S1, "staff"), (S2, "staff"), (SB, "staff")}
    assert invitations(MGR) == {NEW} and invitations(MGR2) == {OTHER} and invitations(BMGR) == {NEW, OTHER}
    # the audit log and the business record stay the Owner's
    for who in (MGR, BMGR):
        r = client.get(f"{world['base']}/permission-decisions", headers=auth(who))
        assert r.status_code == 403 and code(r) == "permission-denied"
        assert client.get(f"{API}/businesses/{world['business_id']}", headers=auth(who)).status_code in (403, 404)
    # a Manager withdraws a pending Staff invitation of its scope — not one outside it
    r = _post(client, MGR2, f"{world['base']}/invitations/{pending1['invitation_id']}/revoke")
    assert r.status_code == 404 and code(r) == "not-found"
    r = _post(client, MGR, f"{world['base']}/invitations/{pending1['invitation_id']}/revoke", {"reason": "typo"})
    assert r.status_code == 200 and (r.json()["state"], r.json()["revoked_by"]) == ("revoked", MGR)


def test_od30_a_manager_deactivates_reactivates_and_removes_staff_of_its_scope(client, world):
    base, target = world["base"], world[S1]
    assert client.get(f"{API}/shops/{world['shop1']}/permissions/mine", headers=auth(S1)).status_code == 200

    r = _post(client, MGR, f"{base}/members/{target}/deactivate", {"reason": "on leave"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["state"], body["deactivated_by"], body["deactivation_reason"], body["revoked_at"]) == (
        "deactivated", MGR, "on leave", None)
    assert body["deactivated_at"] and (body["role"], body["duty_profile"], body["shop_id"]) == (
        "staff", "cashier", world["shop1"])
    # not in force: refused on the next request, not listed among the person's authorities; still listed for governors
    assert client.get(f"{API}/shops/{world['shop1']}/permissions/mine", headers=auth(S1)).status_code == 404
    assert client.get(f"{API}/me/memberships", headers=auth(S1)).json()["authorities"] == []
    assert {m["user_uuid"]: m["state"] for m in client.get(f"{base}/members", headers=auth(MGR)).json()["members"]} == {
        S1: "deactivated"}
    r = _post(client, MGR, f"{base}/members/{target}/deactivate")
    assert r.status_code == 409 and code(r) == "membership-deactivated"
    # a deactivated person cannot be invited "around" the deactivation into the same scope
    r = _post(client, MGR, f"{base}/invitations", {"invitee_user_uuid": S1, "role": "staff",
                                                   "duty_profile": "cashier", "shop_id": world["shop1"]})
    assert r.status_code == 409 and code(r) == "membership-exists"

    r = _post(client, MGR, f"{base}/members/{target}/reactivate")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["state"], body["deactivated_by"], body["deactivated_at"], body["deactivation_reason"]) == (
        "active", None, None, None)
    assert (body["membership_id"], body["duty_profile"], body["shop_id"], body["granted_by"]) == (
        target, "cashier", world["shop1"], OWNER)                    # exactly as it was granted
    assert client.get(f"{API}/shops/{world['shop1']}/permissions/mine", headers=auth(S1)).status_code == 200
    r = _post(client, MGR, f"{base}/members/{target}/reactivate")
    assert r.status_code == 409 and code(r) == "membership-not-deactivated"

    r = _post(client, MGR, f"{base}/members/{target}/revoke", {"reason": "left"})
    assert r.status_code == 200, r.text
    assert (r.json()["state"], r.json()["revoked_by"], r.json()["revocation_reason"]) == ("revoked", MGR, "left")
    assert client.get(f"{API}/shops/{world['shop1']}/permissions/mine", headers=auth(S1)).status_code == 404
    for action in ("deactivate", "reactivate", "revoke"):
        r = _post(client, MGR, f"{base}/members/{target}/{action}")
        assert r.status_code == 409 and code(r) == "membership-not-active", action

    d = [x for x in _decisions(client, world) if x["actor_user_uuid"] == MGR]
    assert [(x["permission"], x["effect"], x["outcome"]) for x in d] == [
        ("staff.staff.deactivate", "performed", "allowed"), ("staff.staff.reactivate", "performed", "allowed"),
        ("staff.staff.remove", "performed", "allowed")]
    assert all(x["actor_role"] == "manager" and x["membership_id"] == world[MGR] and x["shop_id"] == world["shop1"]
               and target in x["detail"] and S1 in x["detail"] for x in d)


def test_od30_a_deactivated_staff_member_can_be_removed_and_the_owner_does_the_same(client, world):
    base = world["base"]
    r = _post(client, OWNER, f"{base}/members/{world[SB]}/deactivate", {"reason": "review"})
    assert r.status_code == 200 and (r.json()["state"], r.json()["deactivated_by"]) == ("deactivated", OWNER)
    r = _post(client, BMGR, f"{base}/members/{world[SB]}/reactivate")          # the business-wide Manager's scope
    assert r.status_code == 200 and r.json()["state"] == "active"
    r = _post(client, BMGR, f"{base}/members/{world[S2]}/deactivate")
    assert r.status_code == 200 and r.json()["deactivated_by"] == BMGR
    r = _post(client, MGR2, f"{base}/members/{world[S2]}/revoke", {"reason": "removed while deactivated"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["state"], body["revoked_by"], body["deactivated_by"]) == ("revoked", MGR2, BMGR)   # history kept


# ----------------------------- a Manager, outside its scope -----------------------------

def test_od30_a_shop_manager_reaches_no_other_shop_and_not_the_whole_business(client, world):
    base = world["base"]
    before = len(_decisions(client, world))
    attempts = {
        "invite into another shop": _post(client, MGR, f"{base}/invitations", {
            "invitee_user_uuid": NEW, "role": "staff", "duty_profile": "cashier", "shop_id": world["shop2"]}),
        "invite business-wide": _post(client, MGR, f"{base}/invitations", {
            "invitee_user_uuid": NEW, "role": "staff", "duty_profile": "cashier"}),
        "invite into another business's shop": _post(client, MGR, f"{base}/invitations", {
            "invitee_user_uuid": NEW, "role": "staff", "duty_profile": "cashier", "shop_id": world["x_shop"]}),
    }
    assert {k: (r.status_code, code(r)) for k, r in attempts.items()} == {k: (403, "outside-scope") for k in attempts}
    for target in (world[S2], world[SB], world[X_STAFF], "no-such-membership"):
        for action in ("revoke", "deactivate", "reactivate"):
            r = _post(client, MGR, f"{base}/members/{target}/{action}")
            assert (r.status_code, code(r)) == (404, "not-found"), (target, action)
    # nothing changed, and every attempt is in the Owner's log as a refusal of this Manager
    assert {_state(client, world, world[m]) for m in (S1, S2, SB)} == {"active"}
    refused = _decisions(client, world)[before:]
    assert len(refused) == 3 + 4 * 3
    assert {(d["actor_user_uuid"], d["actor_role"], d["effect"], d["outcome"], d["reason"]) for d in refused} == {
        (MGR, "manager", "refused", "denied", "outside-scope")}
    assert {d["permission"] for d in refused} == {"staff.staff.assign", "staff.member.remove",
                                                  "staff.member.deactivate"}
    # another business altogether: the uniform 404 of a stranger, for a Manager as for anybody
    x = f"{API}/businesses/{world['x_business_id']}"
    for r in (client.get(f"{x}/members", headers=auth(MGR)),
              _post(client, MGR, f"{x}/invitations", {"invitee_user_uuid": NEW, "role": "staff",
                                                      "duty_profile": "cashier", "shop_id": world["x_shop"]}),
              _post(client, MGR, f"{x}/members/{world[X_STAFF]}/revoke"),
              _post(client, MGR, f"{x}/members/{world[X_STAFF]}/deactivate"),
              _post(client, BMGR, f"{x}/members/{world[X_STAFF]}/revoke")):
        assert (r.status_code, code(r)) == (404, "not-found")
    assert client.get(f"{API}/shops/{world['x_shop']}/permissions/mine", headers=auth(X_STAFF)).status_code == 200


def test_od30_a_manager_never_appoints_removes_or_deactivates_a_manager(client, world):
    """Owner exclusivity: for a Manager — shop-scoped or business-wide — another Manager's membership is the same
    uniform 404 as a membership that does not exist; its own is refused; a Manager invitation is 403."""
    base = world["base"]
    for who in (MGR, BMGR):
        for scope in (world["shop1"], None):
            body = {"invitee_user_uuid": NEW, "role": "manager"}
            if scope:
                body["shop_id"] = scope
            r = _post(client, who, f"{base}/invitations", body)
            assert (r.status_code, code(r)) == (403, "permission-denied"), (who, scope)
        for target in (world[MGR], world[MGR2], world[BMGR]):
            for action in ("revoke", "deactivate", "reactivate"):
                r = _post(client, who, f"{base}/members/{target}/{action}")
                assert (r.status_code, code(r)) == (404, "not-found"), (who, target, action)
    assert {_state(client, world, world[m]) for m in (MGR, MGR2, BMGR)} == {"active"}
    assert not [i for i in client.get(f"{base}/invitations", headers=auth(OWNER)).json()["invitations"]
                if i["invitee_user_uuid"] == NEW]
    refused = [d for d in _decisions(client, world) if d["effect"] == "refused"]
    assert {d["permission"] for d in refused if d["reason"] == "permission-denied"} == {"staff.manager.appoint"}
    assert len([d for d in refused if d["permission"] == "staff.manager.appoint"]) == 4
    # the Owner alone removes a Manager — and does not "deactivate" one (a Manager is appointed and removed)
    r = _post(client, OWNER, f"{base}/members/{world[MGR2]}/deactivate")
    assert (r.status_code, code(r)) == (409, "deactivation-staff-only")
    r = _post(client, OWNER, f"{base}/members/{world[MGR2]}/revoke", {"reason": "replaced"})
    assert r.status_code == 200 and (r.json()["state"], r.json()["revoked_by"]) == ("revoked", OWNER)
    appointed = member(client, OWNER, world["business_id"], NEW, "manager", shop_id=world["shop2"])
    assert appointed["role"] == "manager" and appointed["granted_by"] == OWNER


def test_od29_only_a_predefined_duty_profile_can_be_assigned(client, world):
    for profile in ("supervisor", "owner", "manager", "cashier,stock_assistant", "", None):
        body = {"invitee_user_uuid": NEW, "role": "staff", "shop_id": world["shop1"]}
        if profile is not None:
            body["duty_profile"] = profile
        for who in (MGR, OWNER):
            r = _post(client, who, f"{world['base']}/invitations", body)
            assert (r.status_code, code(r)) == (422, "duty-profile-required"), (who, profile)
    r = _post(client, MGR, f"{world['base']}/invitations", {"invitee_user_uuid": NEW, "role": "staff",
                                                             "duty_profile": "cashier", "shop_id": world["shop1"],
                                                             "permissions": ["payments.refund.issue"]})
    assert r.status_code == 201                                     # an unknown field grants nothing: the profile only
    m = accept(client, NEW, r.json()["invitation_id"])
    assert perms.evaluate("payments.refund.issue", m["role"], m["duty_profile"]) == perms.DENIED


def test_od29_the_database_admits_no_duty_profile_outside_the_predefined_set(client, world, db_session):
    for table, column in (("membership_invitations", "duty_profile"), ("memberships", "duty_profile")):
        with pytest.raises(DBAPIError):
            db_session.execute(text(f"UPDATE {table} SET {column} = 'supervisor' WHERE role = 'staff'"))
            db_session.commit()
        db_session.rollback()
    assert db_session.query(MembershipInvitation).filter_by(duty_profile="supervisor").count() == 0
    assert db_session.query(Membership).filter_by(duty_profile="supervisor").count() == 0


def test_od30_a_manager_cannot_grant_beyond_its_own_authority(client, world):
    """A SYNTHETIC, test-only grid (never loaded in production; removed by the fixture) gives the cashier profile an
    operation and takes that same operation from the Manager: the Manager can then neither invite a cashier nor
    reactivate one — and can still invite a profile that holds nothing beyond its own authority."""
    r = _post(client, MGR, f"{world['base']}/members/{world[S1]}/deactivate")
    assert r.status_code == 200
    perms.apply_grid(perms.validate_grid({
        "approval_reference": "SYNTHETIC TEST GRID (test_staff_management.py) — not an Owner approval",
        "grid": {"inventory.stock.adjust": {"manager": "denied", "staff:cashier": "allowed"},
                 "sales.order.read": {"staff:sales_assistant": "allowed"}}}))
    try:
        r = _post(client, MGR, f"{world['base']}/invitations", {
            "invitee_user_uuid": NEW, "role": "staff", "duty_profile": "cashier", "shop_id": world["shop1"]})
        assert (r.status_code, code(r)) == (403, "grant-beyond-authority")
        r = _post(client, MGR, f"{world['base']}/members/{world[S1]}/reactivate")
        assert (r.status_code, code(r)) == (403, "grant-beyond-authority")
        r = _post(client, MGR, f"{world['base']}/invitations", {
            "invitee_user_uuid": NEW, "role": "staff", "duty_profile": "sales_assistant", "shop_id": world["shop1"]})
        assert r.status_code == 201, r.text
    finally:
        perms.apply_grid(None)
    assert _state(client, world, world[S1]) == "deactivated"
    refused = [d for d in _decisions(client, world) if d["reason"] == "grant-beyond-authority"]
    assert [(d["actor_user_uuid"], d["permission"], d["effect"]) for d in refused] == [
        (MGR, "staff.staff.assign", "refused"), (MGR, "staff.staff.reactivate", "refused")]


# ----------------------------- Staff -----------------------------

def test_od29_staff_grant_nothing_to_themselves_or_to_other_staff(client, world):
    base = world["base"]
    before = len(_decisions(client, world))
    attempts = [
        client.get(f"{base}/members", headers=auth(S1)),
        client.get(f"{base}/invitations", headers=auth(S1)),
        _post(client, S1, f"{base}/invitations", {"invitee_user_uuid": NEW, "role": "staff",
                                                  "duty_profile": "cashier", "shop_id": world["shop1"]}),
        _post(client, S1, f"{base}/invitations", {"invitee_user_uuid": S1, "role": "staff",
                                                  "duty_profile": "stock_assistant", "shop_id": world["shop1"]}),
        _post(client, S1, f"{base}/invitations", {"invitee_user_uuid": S1, "role": "manager"}),
        _post(client, S1, f"{base}/members/{world[S2]}/revoke"),
        _post(client, S1, f"{base}/members/{world[S2]}/deactivate"),
        _post(client, S1, f"{base}/members/{world[S1]}/reactivate"),
        _post(client, S1, f"{base}/members/{world[MGR]}/revoke"),
    ]
    assert [(r.status_code, code(r)) for r in attempts] == [(403, "permission-denied")] * len(attempts)
    refused = _decisions(client, world)[before:]
    assert len(refused) == len(attempts)
    assert {(d["actor_user_uuid"], d["actor_role"], d["effect"], d["outcome"]) for d in refused} == {
        (S1, "staff", "refused", "denied")}
    assert {_state(client, world, world[m]) for m in (S1, S2, MGR)} == {"active"}
    mine = client.get(f"{API}/shops/{world['shop1']}/permissions/mine", headers=auth(S1)).json()
    assert (mine["role"], mine["duty_profile"]) == ("staff", "cashier")           # unchanged


# ----------------------------- when a Manager is removed -----------------------------

def test_od30_a_removed_manager_manages_nobody_and_its_unanswered_invitations_are_withdrawn(client, world):
    """Settled by the decision: authority is the Manager's only while it is a Manager. NOT settled (what happens to
    the grants of a removed Manager) and kept on the safe minimum: unanswered invitations are withdrawn, like its
    unused approvals; Staff memberships already accepted stand."""
    base = world["base"]
    accepted = member(client, MGR, world["business_id"], NEW, "staff", duty_profile="cashier", shop_id=world["shop1"])
    pending = invite(client, MGR, world["business_id"], OTHER, "staff", duty_profile="cashier",
                     shop_id=world["shop1"])
    r = _post(client, OWNER, f"{base}/members/{world[MGR]}/revoke", {"reason": "removed"})
    assert r.status_code == 200, r.text
    # refused on the next request, everywhere
    for r in (client.get(f"{base}/members", headers=auth(MGR)),
              _post(client, MGR, f"{base}/invitations", {"invitee_user_uuid": "sm-late", "role": "staff",
                                                         "duty_profile": "cashier", "shop_id": world["shop1"]}),
              _post(client, MGR, f"{base}/members/{world[S1]}/revoke"),
              _post(client, MGR, f"{base}/members/{world[S1]}/deactivate")):
        assert (r.status_code, code(r)) == (404, "not-found")
    assert _state(client, world, world[S1]) == "active"
    # the invitation nobody answered is withdrawn (by the Owner's act) and cannot be accepted
    inv = next(i for i in client.get(f"{base}/invitations", headers=auth(OWNER)).json()["invitations"]
               if i["invitation_id"] == pending["invitation_id"])
    assert (inv["state"], inv["revoked_by"]) == ("revoked", OWNER)
    r = client.post(f"{API}/me/invitations/{pending['invitation_id']}/accept", headers=auth(OTHER))
    assert (r.status_code, code(r)) == (409, "invitation-not-pending")
    # the membership already accepted stands, with its grantor on record
    assert _state(client, world, accepted["membership_id"]) == "active"
    assert accepted["granted_by"] == MGR
    removal = [d for d in _decisions(client, world) if d["permission"] == "staff.manager.remove"][-1]
    assert '"invitations_withdrawn": 1' in removal["detail"] and removal["actor_user_uuid"] == OWNER


# ----------------------------- history -----------------------------

@pytest.mark.parametrize("statement", [
    "UPDATE memberships SET suspended_at = CURRENT_TIMESTAMP, suspended_by = 'x' WHERE id = :manager",
    "UPDATE memberships SET suspended_at = CURRENT_TIMESTAMP WHERE id = :staff",
    "UPDATE memberships SET suspended_at = CURRENT_TIMESTAMP, suspended_by = 'x', duty_profile = 'cashier', "
    "role = 'staff' WHERE id = :manager",
    "UPDATE memberships SET suspended_at = CURRENT_TIMESTAMP, suspended_by = 'x', duty_profile = 'stock_assistant' "
    "WHERE id = :staff",
    "UPDATE memberships SET suspension_reason = 'no deactivation' WHERE id = :staff",
], ids=["deactivate-a-manager", "deactivation-without-a-person", "demote-while-deactivating",
        "change-profile-while-deactivating", "a-reason-without-a-deactivation"])
def test_od30_the_database_admits_only_the_deactivation_of_a_staff_membership(client, world, db_session, statement):
    """A database rule for every writer (PostgreSQL: the guard + the CHECK; SQLite: the trigger): what was granted
    never changes, a Manager's membership is never deactivated, a deactivation names who."""
    with pytest.raises(DBAPIError):
        db_session.execute(text(statement), {"manager": world[MGR], "staff": world[S1]})
        db_session.commit()
    db_session.rollback()
    rows = {m.id: (m.role, m.duty_profile, m.suspended_at) for m in db_session.query(Membership).filter(
        Membership.id.in_([world[MGR], world[S1]]))}
    assert rows == {world[MGR]: ("manager", None, None), world[S1]: ("staff", "cashier", None)}
