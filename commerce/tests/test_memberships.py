"""M8 / WP-C8 — memberships, invitations and the governance rules (F-08 … F-10), through the API with real tokens.

Runs on SQLite and, in the second pass of ``ci/test-backend.sh commerce``, on PostgreSQL as the restricted runtime
role under the production row-level security (every request binds its own verified principal).

  * the Owner is ``businesses.owner_user_uuid`` — never a membership row;
  * a membership exists only when the INVITED person accepts; nobody else can, whatever they know;
  * invitations expire and can be revoked; a membership ends by date or by revocation and stays as history;
  * only the Owner appoints and removes the Manager (OD-30, decided 2026-12-08); Staff manage nobody (OD-29).
    What a Manager may do for the Staff of its scope: tests/test_staff_management.py;
  * nobody grants beyond their own authority; every governance change is attributed.

Reconciliation 2026-12-15: three tests here pinned the superseded engineering safe minimum "a Manager manages no
Staff" (the ``manager`` case of ``test_only_the_owner_invites_removes_and_reads_the_members``, two assertions of
``test_nobody_grants_beyond_their_own_authority`` and the Staff case of
``test_the_service_refuses_a_grant_by_a_non_owner_even_when_called_directly``). They now assert the Owner's
decision; nothing else in them changed, and the Staff case of the first is extended, not loosened.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.commerce.core import permissions as perms
from PE.commerce.main import app
from PE.commerce.models.governance import Membership, MembershipInvitation, PermissionDecision
from PE.commerce.services import memberships

from .governance_support import API, accept, auth, business, code, invite, make_client, member, shop

OWNER, MANAGER, STAFF, OTHER, OUTSIDER = "c8-owner", "c8-manager", "c8-staff", "c8-other", "c8-outsider"


@pytest.fixture
def client(db_session):
    yield make_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def biz(client):
    b = business(client, OWNER, "Alpha Traders")
    s1 = shop(client, OWNER, "Alpha One", b["business_id"])
    s2 = shop(client, OWNER, "Alpha Two", b["business_id"], lat=-1.30)
    return {"business_id": b["business_id"], "shop1": s1["id"], "shop2": s2["id"]}


def _members(client, business_id, who=OWNER, **params):
    return client.get(f"{API}/businesses/{business_id}/members", params=params, headers=auth(who))


# ----------------------------- the Owner is not a membership -----------------------------

def test_the_owner_authority_is_the_business_record_not_a_membership_row(client, biz, db_session):
    r = client.get(f"{API}/me/memberships", headers=auth(OWNER))
    assert r.status_code == 200
    (authority,) = r.json()["authorities"]
    assert authority["role"] == "owner" and authority["membership_id"] is None
    assert authority["business_id"] == biz["business_id"] and authority["shop_id"] is None
    assert {s["shop_id"] for s in authority["shops"]} == {biz["shop1"], biz["shop2"]}
    members = _members(client, biz["business_id"]).json()["members"]
    assert [(m["role"], m["user_uuid"], m["membership_id"]) for m in members] == [("owner", OWNER, None)]
    assert db_session.query(Membership).count() == 0           # no row was written for the Owner


def test_no_membership_row_can_carry_the_owner_role(client, biz, db_session):
    """The database admits ``manager`` and ``staff`` only: a second Owner authority cannot be written."""
    invitation = invite(client, OWNER, biz["business_id"], OTHER, "manager")
    with pytest.raises(DBAPIError):
        db_session.execute(text(
            "INSERT INTO memberships (id, business_id, user_uuid, role, invitation_id, granted_by, granted_at) "
            "VALUES ('m-owner', :b, :u, 'owner', :i, :g, CURRENT_TIMESTAMP)"),
            {"b": biz["business_id"], "u": OTHER, "i": invitation["invitation_id"], "g": OWNER})
        db_session.commit()
    db_session.rollback()


# ----------------------------- invitation → membership -----------------------------

def test_a_manager_exists_only_after_the_invited_person_accepts(client, biz):
    invitation = invite(client, OWNER, biz["business_id"], MANAGER, "manager")
    assert invitation["state"] == "pending" and invitation["invited_by"] == OWNER
    assert invitation["business_name"] == "Alpha Traders"
    assert client.get(f"{API}/me/memberships", headers=auth(MANAGER)).json()["authorities"] == []
    assert len(_members(client, biz["business_id"]).json()["members"]) == 1          # nothing granted yet

    mine = client.get(f"{API}/me/invitations", headers=auth(MANAGER)).json()["invitations"]
    assert [i["invitation_id"] for i in mine] == [invitation["invitation_id"]]
    membership = accept(client, MANAGER, invitation["invitation_id"])
    assert membership["role"] == "manager" and membership["user_uuid"] == MANAGER
    assert membership["granted_by"] == OWNER and membership["state"] == "active" and membership["shop_id"] is None
    assert membership["invitation_id"] == invitation["invitation_id"]

    (authority,) = client.get(f"{API}/me/memberships", headers=auth(MANAGER)).json()["authorities"]
    assert authority["role"] == "manager" and authority["membership_id"] == membership["membership_id"]
    assert authority["business_name"] == "Alpha Traders"
    assert {s["shop_id"] for s in authority["shops"]} == {biz["shop1"], biz["shop2"]}
    state = client.get(f"{API}/me/invitations", headers=auth(MANAGER)).json()["invitations"][0]["state"]
    assert state == "accepted"
    assert accept(client, MANAGER, invitation["invitation_id"], expect=409)["detail"]["code"] == "invitation-not-pending"


def test_staff_carry_a_duty_profile_and_may_be_scoped_to_one_shop(client, biz):
    membership = member(client, OWNER, biz["business_id"], STAFF, "staff", duty_profile="cashier",
                        shop_id=biz["shop1"])
    assert (membership["role"], membership["duty_profile"], membership["shop_id"]) == ("staff", "cashier", biz["shop1"])
    (authority,) = client.get(f"{API}/me/memberships", headers=auth(STAFF)).json()["authorities"]
    assert [s["shop_id"] for s in authority["shops"]] == [biz["shop1"]]
    # in its shop the person is Staff; in the business's OTHER shop it is nobody (the uniform 404)
    r = client.get(f"{API}/shops/{biz['shop1']}/permissions/mine", headers=auth(STAFF))
    assert r.status_code == 200 and r.json()["role"] == "staff" and r.json()["duty_profile"] == "cashier"
    r = client.get(f"{API}/shops/{biz['shop2']}/permissions/mine", headers=auth(STAFF))
    assert r.status_code == 404 and code(r) == "not-found"


@pytest.mark.parametrize("who", [OUTSIDER, OWNER, STAFF], ids=["a-stranger", "the-owner", "another-member"])
def test_only_the_invited_person_can_accept_or_decline(client, biz, db_session, who):
    """Knowing the invitation's id gives nobody anything: there is no token, and acceptance is the invited
    Weespas subject's alone."""
    member(client, OWNER, biz["business_id"], STAFF, "staff", duty_profile="cashier")
    invitation = invite(client, OWNER, biz["business_id"], MANAGER, "manager")
    for action in ("accept", "decline"):
        r = client.post(f"{API}/me/invitations/{invitation['invitation_id']}/{action}", headers=auth(who))
        assert r.status_code == 404 and code(r) == "not-found", (action, r.text)
    db_session.expire_all()
    assert db_session.query(MembershipInvitation).filter_by(id=invitation["invitation_id"]).one().state == "pending"
    assert db_session.query(Membership).filter_by(user_uuid=who, role="manager").count() == 0
    assert db_session.query(Membership).filter_by(user_uuid=MANAGER).count() == 0
    # a stranger does not even see it
    assert invitation["invitation_id"] not in [
        i["invitation_id"] for i in client.get(f"{API}/me/invitations", headers=auth(OUTSIDER)).json()["invitations"]]


def test_an_invitation_expires(client, biz, monkeypatch):
    invitation = invite(client, OWNER, biz["business_id"], MANAGER, "manager", expires_in_hours=1)
    later = datetime.now(timezone.utc) + timedelta(hours=2)
    monkeypatch.setattr(memberships, "utcnow", lambda: later)
    r = client.post(f"{API}/me/invitations/{invitation['invitation_id']}/accept", headers=auth(MANAGER))
    assert r.status_code == 410 and code(r) == "invitation-expired"
    (seen,) = client.get(f"{API}/me/invitations", headers=auth(MANAGER)).json()["invitations"]
    assert seen["state"] == "expired"
    assert client.get(f"{API}/me/memberships", headers=auth(MANAGER)).json()["authorities"] == []
    # the Owner may invite again: the expired offer is closed and a new one made
    again = invite(client, OWNER, biz["business_id"], MANAGER, "manager")
    assert again["invitation_id"] != invitation["invitation_id"] and again["state"] == "pending"


def test_the_expiry_asked_for_is_bounded(client, biz):
    r = client.post(f"{API}/businesses/{biz['business_id']}/invitations", headers=auth(OWNER),
                    json={"invitee_user_uuid": MANAGER, "role": "manager", "expires_in_hours": 100000})
    assert r.status_code == 422 and code(r) == "expiry-invalid"


def test_the_owner_revokes_a_pending_invitation(client, biz):
    invitation = invite(client, OWNER, biz["business_id"], MANAGER, "manager")
    r = client.post(f"{API}/businesses/{biz['business_id']}/invitations/{invitation['invitation_id']}/revoke",
                    json={"reason": "changed my mind"}, headers=auth(OWNER))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["state"], body["revoked_by"], body["revocation_reason"]) == ("revoked", OWNER, "changed my mind")
    r = client.post(f"{API}/me/invitations/{invitation['invitation_id']}/accept", headers=auth(MANAGER))
    assert r.status_code == 409 and code(r) == "invitation-not-pending"
    assert client.get(f"{API}/me/memberships", headers=auth(MANAGER)).json()["authorities"] == []
    r = client.post(f"{API}/businesses/{biz['business_id']}/invitations/{invitation['invitation_id']}/revoke",
                    json={}, headers=auth(OWNER))
    assert r.status_code == 409 and code(r) == "invitation-not-pending"


def test_the_invited_person_declines(client, biz):
    invitation = invite(client, OWNER, biz["business_id"], MANAGER, "manager")
    r = client.post(f"{API}/me/invitations/{invitation['invitation_id']}/decline", headers=auth(MANAGER))
    assert r.status_code == 200 and r.json()["state"] == "declined" and r.json()["responded_at"]
    assert accept(client, MANAGER, invitation["invitation_id"], expect=409)["detail"]["code"] == "invitation-not-pending"
    states = [i["state"] for i in client.get(f"{API}/businesses/{biz['business_id']}/invitations",
                                             headers=auth(OWNER)).json()["invitations"]]
    assert states == ["declined"]


@pytest.mark.parametrize("body,expected", [
    ({"role": "staff"}, "duty-profile-required"),
    ({"role": "staff", "duty_profile": "treasurer"}, "duty-profile-required"),
    ({"role": "manager", "duty_profile": "cashier"}, "duty-profile-not-allowed"),
    ({"role": "manager", "invitee_user_uuid": OWNER}, "invitee-is-owner"),
    ({"role": "manager", "invitee_user_uuid": "not a subject"}, "invitee-invalid"),
    ({"role": "manager", "shop_id": "no-such-shop"}, "shop-not-in-business"),
], ids=["staff-without-profile", "unknown-profile", "manager-with-profile", "the-owner-itself", "bad-subject",
        "foreign-shop"])
def test_an_invitation_that_makes_no_sense_is_refused(client, biz, body, expected):
    r = client.post(f"{API}/businesses/{biz['business_id']}/invitations", headers=auth(OWNER),
                    json={"invitee_user_uuid": MANAGER, **body})
    assert r.status_code == 422 and code(r) == expected, r.text


def test_the_role_is_manager_or_staff_only(client, biz):
    r = client.post(f"{API}/businesses/{biz['business_id']}/invitations", headers=auth(OWNER),
                    json={"invitee_user_uuid": MANAGER, "role": "owner"})
    assert r.status_code == 422                                   # the schema: no Owner by invitation


def test_a_shop_of_another_business_cannot_be_the_scope(client, biz):
    other = business(client, OTHER, "Beta")
    foreign = shop(client, OTHER, "Beta One", other["business_id"])
    r = client.post(f"{API}/businesses/{biz['business_id']}/invitations", headers=auth(OWNER),
                    json={"invitee_user_uuid": MANAGER, "role": "manager", "shop_id": foreign["id"]})
    assert r.status_code == 422 and code(r) == "shop-not-in-business"


def test_duplicates_and_the_single_manager_per_scope(client, biz):
    """Safe minimum awaiting OD-30: one Manager in force per scope (the business; each shop). A replacement is
    'remove, then appoint'."""
    invite(client, OWNER, biz["business_id"], MANAGER, "manager")
    assert invite(client, OWNER, biz["business_id"], MANAGER, "manager", expect=409)["detail"]["code"] == "invitation-pending"
    (pending,) = client.get(f"{API}/me/invitations", headers=auth(MANAGER)).json()["invitations"]
    first = accept(client, MANAGER, pending["invitation_id"])
    assert invite(client, OWNER, biz["business_id"], MANAGER, "manager", expect=409)["detail"]["code"] == "membership-exists"
    assert invite(client, OWNER, biz["business_id"], OTHER, "manager", expect=409)["detail"]["code"] == "manager-exists"
    # another scope — one shop — has its own Manager
    shop_manager = member(client, OWNER, biz["business_id"], OTHER, "manager", shop_id=biz["shop1"])
    assert shop_manager["shop_id"] == biz["shop1"]
    # replace the business Manager: remove, then appoint
    r = client.post(f"{API}/businesses/{biz['business_id']}/members/{first['membership_id']}/revoke",
                    json={"reason": "replaced"}, headers=auth(OWNER))
    assert r.status_code == 200 and r.json()["state"] == "revoked"
    replacement = member(client, OWNER, biz["business_id"], OUTSIDER, "manager")
    assert replacement["role"] == "manager" and replacement["shop_id"] is None


def test_two_pending_manager_offers_only_one_becomes_the_manager(client, biz):
    a = invite(client, OWNER, biz["business_id"], MANAGER, "manager")
    b = invite(client, OWNER, biz["business_id"], OTHER, "manager")
    accept(client, MANAGER, a["invitation_id"])
    r = client.post(f"{API}/me/invitations/{b['invitation_id']}/accept", headers=auth(OTHER))
    assert r.status_code == 409 and code(r) == "manager-exists"
    assert client.get(f"{API}/me/memberships", headers=auth(OTHER)).json()["authorities"] == []


# ----------------------------- who governs -----------------------------

@pytest.mark.parametrize("role,profile", [("staff", "sales_assistant")], ids=["staff"])
def test_staff_invite_assign_deactivate_remove_and_read_nobody(client, biz, role, profile):
    """OD-29 / OD-30 (decided 2026-12-08): Staff cannot grant themselves permissions or assign permissions to other
    Staff — a Staff member reads, invites, assigns, deactivates, reactivates and removes nobody, itself included.
    (Until 2026-12-15 this test also had a ``manager`` case, for the superseded safe minimum "a Manager manages no
    Staff"; a Manager's rights and limits are tests/test_staff_management.py.)"""
    who = STAFF
    mine = member(client, OWNER, biz["business_id"], who, role, duty_profile=profile)
    victim = member(client, OWNER, biz["business_id"], OTHER, "staff", duty_profile="cashier", shop_id=biz["shop1"])
    pending = invite(client, OWNER, biz["business_id"], OUTSIDER, "staff", duty_profile="cashier")
    base = f"{API}/businesses/{biz['business_id']}"
    attempts = [
        client.get(f"{base}/members", headers=auth(who)),
        client.get(f"{base}/invitations", headers=auth(who)),
        client.get(f"{base}/permission-decisions", headers=auth(who)),
        client.post(f"{base}/invitations", headers=auth(who),
                    json={"invitee_user_uuid": "c8-friend", "role": "staff", "duty_profile": "cashier"}),
        client.post(f"{base}/invitations", headers=auth(who), json={"invitee_user_uuid": "c8-friend", "role": "manager"}),
        client.post(f"{base}/invitations/{pending['invitation_id']}/revoke", json={}, headers=auth(who)),
        client.post(f"{base}/members/{victim['membership_id']}/revoke", json={}, headers=auth(who)),
        client.post(f"{base}/members/{mine['membership_id']}/revoke", json={}, headers=auth(who)),
        client.post(f"{base}/members/{victim['membership_id']}/deactivate", json={}, headers=auth(who)),
        client.post(f"{base}/members/{victim['membership_id']}/reactivate", headers=auth(who)),
        client.post(f"{base}/members/{mine['membership_id']}/deactivate", json={}, headers=auth(who)),
        client.post(f"{base}/invitations", headers=auth(who),
                    json={"invitee_user_uuid": who, "role": "staff", "duty_profile": "cashier"}),
    ]
    assert [(r.status_code, code(r)) for r in attempts] == [(403, "permission-denied")] * len(attempts)
    members = _members(client, biz["business_id"], include_ended="true").json()["members"]
    assert {m["user_uuid"]: m["state"] for m in members} == {OWNER: "active", who: "active", OTHER: "active"}
    # each refusal is attributed
    refused = [d for d in client.get(f"{base}/permission-decisions", headers=auth(OWNER)).json()["decisions"]
               if d["effect"] == "refused"]
    assert len(refused) == len(attempts)
    assert {d["actor_user_uuid"] for d in refused} == {who} and {d["actor_role"] for d in refused} == {role}
    assert {d["outcome"] for d in refused} == {"denied"}


def test_a_shop_scoped_members_refused_business_request_is_attributed_to_its_shop(client, biz):
    """A Staff member of ONE shop asks for something of the business: refused (403), and the refusal is in the log
    under the shop the membership names — on both engines (the database admits a member's row for its own shop)."""
    member(client, OWNER, biz["business_id"], STAFF, "staff", duty_profile="cashier", shop_id=biz["shop2"])
    r = client.get(f"{API}/businesses/{biz['business_id']}/members", headers=auth(STAFF))
    assert r.status_code == 403 and code(r) == "permission-denied"
    refused = [d for d in client.get(f"{API}/businesses/{biz['business_id']}/permission-decisions",
                                     headers=auth(OWNER)).json()["decisions"] if d["effect"] == "refused"]
    assert [(d["actor_user_uuid"], d["permission"], d["shop_id"], d["outcome"]) for d in refused] == [
        (STAFF, "staff.member.read", biz["shop2"], "denied")]


def test_a_stranger_gets_the_uniform_404_for_every_governance_route(client, biz):
    pending = invite(client, OWNER, biz["business_id"], MANAGER, "manager")
    base, shop_base = f"{API}/businesses/{biz['business_id']}", f"{API}/shops/{biz['shop1']}"
    attempts = [
        client.get(f"{base}/members", headers=auth(OUTSIDER)),
        client.get(f"{base}/invitations", headers=auth(OUTSIDER)),
        client.get(f"{base}/permission-decisions", headers=auth(OUTSIDER)),
        client.get(f"{base}/permissions/mine", headers=auth(OUTSIDER)),
        client.post(f"{base}/invitations", headers=auth(OUTSIDER), json={"invitee_user_uuid": "x1", "role": "manager"}),
        client.post(f"{base}/invitations/{pending['invitation_id']}/revoke", json={}, headers=auth(OUTSIDER)),
        client.get(f"{shop_base}/permissions/mine", headers=auth(OUTSIDER)),
        client.get(f"{shop_base}/approvals", headers=auth(OUTSIDER)),
        client.get(f"{API}/businesses/no-such-business/members", headers=auth(OWNER)),
        client.get(f"{API}/shops/no-such-shop/approvals", headers=auth(OWNER)),
    ]
    assert [(r.status_code, code(r)) for r in attempts] == [(404, "not-found")] * len(attempts)


def test_nobody_grants_beyond_their_own_authority():
    owner = memberships.Authority("o", "b", None, perms.OWNER)
    manager = memberships.Authority("m", "b", None, perms.MANAGER, None, "m1")
    staff = memberships.Authority("s", "b", None, perms.STAFF, "cashier", "m2")
    assert memberships.grant_within_authority(owner, perms.MANAGER, None)
    assert memberships.grant_within_authority(owner, perms.STAFF, "cashier")
    assert not memberships.grant_within_authority(staff, perms.MANAGER, None)     # a Manager can more than Staff
    assert memberships.grant_within_authority(manager, perms.STAFF, "cashier")    # within authority, and …
    assert manager.outcome("staff.staff.assign") == perms.ALLOWED                 # … permitted (OD-30, 2026-12-08)
    assert manager.outcome("staff.manager.appoint") == manager.outcome("staff.manager.remove") == perms.DENIED
    # (a Manager role is not "beyond" a Manager's authority — what forbids it is the Owner's exclusive permission)
    for key in ("staff.staff.assign", "staff.staff.remove", "staff.staff.deactivate", "staff.staff.reactivate",
                "staff.manager.appoint", "staff.manager.remove", "staff.invitation.create", "staff.member.remove"):
        assert staff.outcome(key) == perms.DENIED, key                            # Staff grant nothing (OD-29)
    assert owner.outcome("staff.manager.appoint") == owner.outcome("staff.manager.remove") == perms.ALLOWED


def test_the_service_refuses_a_grant_by_a_non_owner_even_when_called_directly(client, biz, db_session):
    """The service itself — not only the route — keeps OD-30: a Manager appoints no Manager; a Staff member grants
    nothing; and an authority that CLAIMS to be a Manager without a Manager membership in force governs nobody.
    (Until 2026-12-15 the Manager's Staff invitation was refused here too: the superseded safe minimum.)"""
    m = member(client, OWNER, biz["business_id"], MANAGER, "manager")
    s = member(client, OWNER, biz["business_id"], STAFF, "staff", duty_profile="cashier")
    manager = memberships.Authority(MANAGER, biz["business_id"], None, perms.MANAGER, None, m["membership_id"])
    staff = memberships.Authority(STAFF, biz["business_id"], None, perms.STAFF, "cashier", s["membership_id"])
    forged = memberships.Authority(STAFF, biz["business_id"], None, perms.MANAGER, None, s["membership_id"])
    for authority, role, profile, expected in (
            (manager, "manager", None, "permission-denied"), (staff, "manager", None, "permission-denied"),
            (staff, "staff", "cashier", "permission-denied"), (forged, "manager", None, "permission-denied"),
            (forged, "staff", "cashier", "outside-scope")):
        with pytest.raises(memberships.GovernanceError) as exc:
            memberships.invite(db_session, authority, invitee_user_uuid="c8-friend", role=role, duty_profile=profile)
        assert (exc.value.status_code, exc.value.detail) == (403, expected), (authority.user_uuid, role)
    assert db_session.query(MembershipInvitation).filter_by(invitee_user_uuid="c8-friend").count() == 0


# ----------------------------- history -----------------------------

def test_a_removed_member_stays_as_history_with_who_when_and_why(client, biz, db_session):
    m = member(client, OWNER, biz["business_id"], STAFF, "staff", duty_profile="stock_assistant")
    r = client.post(f"{API}/businesses/{biz['business_id']}/members/{m['membership_id']}/revoke",
                    json={"reason": "left the business"}, headers=auth(OWNER))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["state"], body["revoked_by"], body["revocation_reason"]) == ("revoked", OWNER, "left the business")
    assert body["revoked_at"] and body["granted_at"] and body["granted_by"] == OWNER
    assert [x["user_uuid"] for x in _members(client, biz["business_id"]).json()["members"]] == [OWNER]
    ended = _members(client, biz["business_id"], include_ended="true").json()["members"]
    assert [(x["user_uuid"], x["state"]) for x in ended] == [(OWNER, "active"), (STAFF, "revoked")]
    r = client.post(f"{API}/businesses/{biz['business_id']}/members/{m['membership_id']}/revoke", json={},
                    headers=auth(OWNER))
    assert r.status_code == 409 and code(r) == "membership-not-active"
    # the same person may be invited again: a NEW membership, the old one untouched
    again = member(client, OWNER, biz["business_id"], STAFF, "staff", duty_profile="cashier")
    assert again["membership_id"] != m["membership_id"]
    db_session.expire_all()
    assert db_session.query(Membership).filter_by(user_uuid=STAFF).count() == 2


@pytest.mark.parametrize("statement", [
    "DELETE FROM memberships WHERE id = :id",
    "UPDATE memberships SET role = 'manager', duty_profile = NULL WHERE id = :id",
    "UPDATE memberships SET user_uuid = 'someone-else' WHERE id = :id",
    "UPDATE memberships SET ends_at = NULL WHERE id = :id",
    "UPDATE memberships SET granted_by = 'someone-else' WHERE id = :id",
], ids=["delete", "promote", "re-assign", "extend", "re-attribute"])
def test_membership_history_cannot_be_rewritten_in_the_database(client, biz, db_session, statement):
    """A database guard, for every writer: the only change of a membership is its revocation, once."""
    m = member(client, OWNER, biz["business_id"], STAFF, "staff", duty_profile="cashier",
               membership_ends_at=(datetime.now(timezone.utc) + timedelta(days=30)).isoformat())
    with pytest.raises(DBAPIError):
        db_session.execute(text(statement), {"id": m["membership_id"]})
        db_session.commit()
    db_session.rollback()
    row = db_session.query(Membership).filter_by(id=m["membership_id"]).one()
    assert (row.role, row.user_uuid, row.granted_by, row.revoked_at) == ("staff", STAFF, OWNER, None)
    assert row.ends_at is not None


def test_a_revocation_is_written_once(client, biz, db_session):
    m = member(client, OWNER, biz["business_id"], STAFF, "staff", duty_profile="cashier")
    client.post(f"{API}/businesses/{biz['business_id']}/members/{m['membership_id']}/revoke", json={"reason": "r1"},
                headers=auth(OWNER))
    with pytest.raises(DBAPIError):
        db_session.execute(text("UPDATE memberships SET revoked_at = NULL, revoked_by = NULL, "
                                "revocation_reason = NULL WHERE id = :id"), {"id": m["membership_id"]})
        db_session.commit()
    db_session.rollback()
    with pytest.raises(DBAPIError):
        db_session.execute(text("UPDATE memberships SET revocation_reason = 'rewritten' WHERE id = :id"),
                           {"id": m["membership_id"]})
        db_session.commit()
    db_session.rollback()


def test_a_membership_cannot_be_written_without_its_accepted_invitation(client, biz, db_session):
    """Whoever writes: no invitation, somebody else's invitation, or other terms than offered → refused."""
    invitation = invite(client, OWNER, biz["business_id"], MANAGER, "staff", duty_profile="cashier")
    insert = ("INSERT INTO memberships (id, business_id, user_uuid, role, duty_profile, invitation_id, granted_by, "
              "granted_at) VALUES (:id, :b, :u, :r, :d, :i, :g, CURRENT_TIMESTAMP)")
    base = {"id": "m-forged", "b": biz["business_id"], "u": MANAGER, "r": "staff", "d": "cashier",
            "i": invitation["invitation_id"], "g": OWNER}
    for change in ({"u": OUTSIDER}, {"r": "manager", "d": None}, {"d": "stock_assistant"}, {"g": OUTSIDER},
                   {"i": "no-such-invitation"}):
        with pytest.raises(DBAPIError):
            db_session.execute(text(insert), {**base, **change})
            db_session.commit()
        db_session.rollback()
    assert db_session.query(Membership).count() == 0


def test_a_membership_ends_on_its_end_date(client, biz, monkeypatch):
    ends = datetime.now(timezone.utc) + timedelta(days=10)
    invitation = invite(client, OWNER, biz["business_id"], STAFF, "staff", duty_profile="cashier",
                        shop_id=biz["shop1"], membership_ends_at=ends.isoformat())
    m = accept(client, STAFF, invitation["invitation_id"])
    assert m["ends_at"] is not None
    assert client.get(f"{API}/shops/{biz['shop1']}/permissions/mine", headers=auth(STAFF)).status_code == 200
    later = ends + timedelta(seconds=1)
    monkeypatch.setattr(memberships, "utcnow", lambda: later)
    r = client.get(f"{API}/shops/{biz['shop1']}/permissions/mine", headers=auth(STAFF))
    assert r.status_code == 404 and code(r) == "not-found"
    assert client.get(f"{API}/me/memberships", headers=auth(STAFF)).json()["authorities"] == []
    ended = _members(client, biz["business_id"], include_ended="true").json()["members"]
    assert [(x["user_uuid"], x["state"]) for x in ended] == [(OWNER, "active"), (STAFF, "expired")]


def test_the_membership_end_must_lie_after_the_invitation(client, biz):
    r = client.post(f"{API}/businesses/{biz['business_id']}/invitations", headers=auth(OWNER),
                    json={"invitee_user_uuid": STAFF, "role": "staff", "duty_profile": "cashier",
                          "membership_ends_at": datetime.now(timezone.utc).isoformat()})
    assert r.status_code == 422 and code(r) == "membership-end-invalid"


# ----------------------------- attribution -----------------------------

def test_every_governance_change_is_attributed(client, biz, db_session):
    invitation = invite(client, OWNER, biz["business_id"], MANAGER, "manager", shop_id=biz["shop1"])
    m = accept(client, MANAGER, invitation["invitation_id"])
    dropped = invite(client, OWNER, biz["business_id"], OTHER, "staff", duty_profile="cashier")
    client.post(f"{API}/businesses/{biz['business_id']}/invitations/{dropped['invitation_id']}/revoke", json={},
                headers=auth(OWNER))
    client.post(f"{API}/businesses/{biz['business_id']}/members/{m['membership_id']}/revoke", json={"reason": "x"},
                headers=auth(OWNER))
    r = client.get(f"{API}/businesses/{biz['business_id']}/permission-decisions", headers=auth(OWNER))
    assert r.status_code == 200
    every = list(reversed(r.json()["decisions"]))
    # (registering the business and opening its two shops were the Owner's too: attributed by services/attribution.py)
    assert [d["permission"] for d in every if not d["permission"].startswith("staff.")] == [
        "shop_profile.business.register", "shop_profile.shop.create", "shop_profile.shop.create"]
    decisions = [d for d in every if d["permission"].startswith("staff.")]
    assert [(d["permission"], d["effect"], d["outcome"]) for d in decisions] == [
        ("staff.manager.appoint", "performed", "allowed"),
        ("staff.staff.assign", "performed", "allowed"),
        ("staff.invitation.revoke", "performed", "allowed"),
        ("staff.manager.remove", "performed", "allowed"),
    ]
    assert {d["actor_user_uuid"] for d in decisions} == {OWNER} and {d["actor_role"] for d in decisions} == {"owner"}
    assert decisions[0]["shop_id"] == biz["shop1"] and decisions[3]["shop_id"] == biz["shop1"]
    assert MANAGER in decisions[0]["detail"] and m["membership_id"] in decisions[3]["detail"]
    assert dropped["invitation_id"] in decisions[2]["detail"]
    assert all(d["operation_ref"].startswith("POST /api/v1/businesses/") for d in decisions)
    assert every[1]["shop_id"] == biz["shop1"] and every[2]["shop_id"] == biz["shop2"]
    assert {d["business_id"] for d in every} == {biz["business_id"]}
    # the log is append-only in the database
    with pytest.raises(DBAPIError):
        db_session.execute(text("UPDATE permission_decisions SET actor_user_uuid = 'x'"))
        db_session.commit()
    db_session.rollback()
    with pytest.raises(DBAPIError):
        db_session.execute(text("DELETE FROM permission_decisions"))
        db_session.commit()
    db_session.rollback()
    assert db_session.query(PermissionDecision).count() == len(every) == 7


def test_a_weespas_staff_or_admin_role_opens_nothing(client, biz):
    """Business roles are not Weespas roles: a platform staff / admin token is a stranger to the business."""
    member(client, OWNER, biz["business_id"], MANAGER, "manager")
    for role in ("staff", "admin"):
        for path in (f"/businesses/{biz['business_id']}/members", f"/businesses/{biz['business_id']}/invitations",
                     f"/shops/{biz['shop1']}/approvals", f"/shops/{biz['shop1']}/permissions/mine"):
            r = client.get(f"{API}{path}", headers=auth("platform-person", role=role))
            assert r.status_code == 404 and code(r) == "not-found", (role, path)
