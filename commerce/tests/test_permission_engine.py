"""M8 / WP-C8 — the permission engine (F-11 … F-13): the catalogue, the safe minimum, an approved grid, and the
approval mechanism end to end (AC-C8-7).

No production route is approval-required under the safe minimum (the Owner has not approved a grid: OD-29). The
mechanism is therefore proven on a probe route — declared and enforced exactly as a production route is
(``@declare`` + ``Depends(authorised)``) — in a test application, under a SYNTHETIC grid applied for the test only.
Runs on SQLite and on PostgreSQL as the restricted runtime role under the production policies and guards.
"""
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core import permissions as perms
from PE.commerce.core.database import get_db
from PE.commerce.core.permissions import MEMBERSHIP, SCOPE_SHOP, declare
from PE.commerce.core.shop_context import APPROVAL_HEADER, Authorised, authorised
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.main import app
from PE.commerce.models.governance import PermissionApproval, PermissionDecision
from PE.commerce.routers.businesses import router as businesses_router
from PE.commerce.routers.governance import router as governance_router
from PE.commerce.routers.sellers import router as sellers_router
from PE.commerce.scripts import permission_docs
from PE.commerce.services import authorisation, memberships

from .governance_support import API, auth, business, code, make_client, member, shop

OWNER, MANAGER, CATALOGUE, SALES, SHOP2_MANAGER, OUTSIDER = (
    "pe-owner", "pe-manager", "pe-catalogue", "pe-sales", "pe-shop2-manager", "pe-outsider")
REPO = Path(__file__).resolve().parents[2]


# ----------------------------- the catalogue and the safe minimum -----------------------------

def test_the_catalogue_covers_the_nine_areas_of_the_agreement():
    assert list(perms.AREAS) == ["shop_profile", "catalogue", "inventory", "sales", "payments", "records",
                                 "customers", "staff", "reputation"]
    for area in perms.AREAS:
        assert [p for p in perms.CATALOGUE if p.area == area], f"area {area} has no permission"
    assert all(p.area in perms.AREAS and p.kind in perms.KINDS and p.key.startswith(p.area + ".")
               for p in perms.CATALOGUE)
    assert len(perms.PERMISSIONS) == len(perms.CATALOGUE)
    assert set(perms.DUTY_PROFILES) == {"sales_assistant", "cashier", "stock_assistant", "catalogue_assistant",
                                        "customer_assistant", "fulfilment_assistant"}
    assert perms.MEMBERSHIP_ROLES == ("manager", "staff")             # the Owner is not a membership role


SAFE_MINIMUM = {                 # kind: (owner, manager, staff)
    perms.GOVERNANCE: ("allowed", "denied", "denied"),
    # OD-30 (decided 2026-12-08; pin EXTENDED on 2026-12-15, nothing loosened): managing Staff is the Owner's and a
    # Manager's — within the scope of its membership (tests/test_staff_management.py) — and never a Staff member's.
    perms.STAFF_MANAGEMENT: ("allowed", "allowed", "denied"),
    perms.OPERATION: ("allowed", "allowed", "denied"),
    perms.APPROVAL: ("allowed", "allowed", "denied"),
    perms.FINANCIAL_READ: ("allowed", "denied", "denied"),
    perms.FINANCIAL_WRITE: ("denied", "denied", "denied"),
    perms.MEMBER: ("allowed", "allowed", "allowed"),
}


@pytest.mark.parametrize("permission", perms.CATALOGUE, ids=lambda p: p.key)
def test_the_safe_minimum_of_every_permission(permission):
    """Owner: governance (and everything a business does today); Manager: operations and approvals; Staff: only the
    assigned duty profile — whose bundle is empty until the Owner approves a grid; nothing financial delegated."""
    owner, manager, staff = SAFE_MINIMUM[permission.kind]
    assert perms.grid_in_force() is None
    assert perms.evaluate(permission.key, perms.OWNER) == owner
    assert perms.evaluate(permission.key, perms.MANAGER) == manager
    for profile in perms.DUTY_PROFILES:
        assert perms.evaluate(permission.key, perms.STAFF, profile) == staff, profile
    assert perms.evaluate(permission.key, perms.STAFF, None) in (staff, "denied")
    assert perms.evaluate(permission.key, "admin") == "denied"         # not a business role


def test_unknown_permissions_roles_and_profiles_are_denied():
    assert perms.evaluate("no.such.permission", perms.OWNER) == "denied"
    assert perms.evaluate("catalogue.listing.update", "staff", "treasurer") == "denied"
    assert perms.evaluate("catalogue.listing.update", "") == "denied"
    assert all(bundle == frozenset() for bundle in perms.PROFILE_BUNDLES.values())


def test_nothing_financial_is_delegable_and_no_grid_can_make_it_so():
    financial = [p for p in perms.CATALOGUE if p.kind in (perms.FINANCIAL_READ, perms.FINANCIAL_WRITE)]
    assert {p.area for p in financial} >= {"payments", "records"}
    assert all(p.kind == perms.FINANCIAL_WRITE for p in perms.CATALOGUE if p.area == "payments")
    assert perms.PERMISSIONS["staff.delegation.grant"].kind == perms.FINANCIAL_WRITE
    for p in financial:
        for subject in ("manager", "staff:cashier"):
            for outcome in ("allowed", "approval_required"):
                with pytest.raises(perms.GridError, match="fixed"):
                    perms.validate_grid({"approval_reference": "x", "grid": {p.key: {subject: outcome}}})
        assert perms.evaluate(p.key, perms.MANAGER) == "denied"
    # the Owner READS financial records and writes none
    assert perms.evaluate("records.receipt.read", perms.OWNER) == "allowed"
    assert perms.evaluate("payments.refund.issue", perms.OWNER) == "denied"


@pytest.mark.parametrize("document,match", [
    ({"grid": {}}, "approval"),
    ({"approval_reference": " ", "grid": {}}, "approval"),
    ({"approval_reference": "x", "status": "PROPOSAL - not approved", "grid": {}}, "PROPOSAL"),
    ({"approval_reference": "x"}, "'grid'"),
    ({"approval_reference": "x", "grid": {"no.such": {"manager": "allowed"}}}, "unknown permission"),
    ({"approval_reference": "x", "grid": {"staff.manager.appoint": {"manager": "allowed"}}}, "fixed"),
    ({"approval_reference": "x", "grid": {"staff.staff.assign": {"manager": "allowed"}}}, "fixed"),
    ({"approval_reference": "x", "grid": {"staff.approval.decide": {"staff:cashier": "allowed"}}}, "fixed"),
    ({"approval_reference": "x", "grid": {"catalogue.listing.update": {"owner": "denied"}}}, "unknown subject"),
    ({"approval_reference": "x", "grid": {"catalogue.listing.update": {"staff:treasurer": "allowed"}}}, "unknown subject"),
    ({"approval_reference": "x", "grid": {"catalogue.listing.update": {"manager": "maybe"}}}, "unknown outcome"),
], ids=["no-approval", "blank-approval", "a-proposal", "no-grid", "unknown-permission", "manager-appoints-manager",
        "manager-assigns-staff", "staff-approves", "the-owner", "unknown-profile", "unknown-outcome"])
def test_a_grid_that_is_not_an_approved_adjustment_of_operations_is_refused(document, match):
    with pytest.raises(perms.GridError, match=match):
        perms.validate_grid(document)


@pytest.fixture
def grid():
    """A SYNTHETIC grid, for the test only — never the proposal, never policy."""
    def apply(outcomes):
        perms.apply_grid(perms.validate_grid({"approval_reference": "TEST-ONLY synthetic grid", "grid": outcomes}))
    yield apply
    perms.apply_grid(None)


def test_an_approved_grid_changes_exactly_what_it_names(grid):
    grid({"catalogue.listing.update": {"staff:catalogue_assistant": "allowed", "staff:sales_assistant":
                                       "approval_required", "manager": "approval_required"}})
    assert perms.evaluate("catalogue.listing.update", "staff", "catalogue_assistant") == "allowed"
    assert perms.evaluate("catalogue.listing.update", "staff", "sales_assistant") == "approval_required"
    assert perms.evaluate("catalogue.listing.update", "staff", "cashier") == "denied"
    assert perms.evaluate("catalogue.listing.update", "manager") == "approval_required"
    assert perms.evaluate("catalogue.listing.update", "owner") == "allowed"            # never the Owner
    assert perms.evaluate("catalogue.listing.delete", "staff", "catalogue_assistant") == "denied"
    assert "approved grid" in perms.policy_label()
    perms.apply_grid(None)
    assert perms.evaluate("catalogue.listing.update", "staff", "catalogue_assistant") == "denied"
    assert perms.policy_label() == perms.POLICY_SAFE_MINIMUM


def test_the_proposal_is_a_document_for_the_owner_and_not_policy(tmp_path):
    """OD-29: the proposal is generated for review, refused by the loader, and imported by nothing in the service."""
    document = permission_docs.proposal_document()
    assert document["status"].startswith("PROPOSAL") and document["approval_reference"] == ""
    with pytest.raises(perms.GridError):
        perms.validate_grid(document)
    with pytest.raises(perms.GridError):
        perms.load_grid_file(str(REPO / "docs" / "commerce" / "permission-grid-proposal.json"))
    # … but it IS a well-formed grid of operation permissions only: with the Owner's approval it would load
    approved = perms.validate_grid({**document, "status": "approved", "approval_reference": "TEST-ONLY"})
    assert approved.outcomes and all(perms.PERMISSIONS[k].kind == perms.OPERATION for k in approved.outcomes)
    assert perms.grid_in_force() is None
    offenders = []
    for path in (REPO / "commerce").rglob("*.py"):
        rel = path.relative_to(REPO / "commerce").as_posix()
        if rel.startswith("tests/") or rel == "scripts/permission_docs.py":
            continue
        if re.search(r"^\s*(from|import)\s.*permission_docs", path.read_text(encoding="utf-8"), re.M):
            offenders.append(rel)
    assert offenders == []
    for name in ("permission-grid-proposal.md", "permission-catalogue.md"):
        assert (REPO / "docs" / "commerce" / name).exists()
    assert "NOT POLICY" in (REPO / "docs" / "commerce" / "permission-grid-proposal.md").read_text(encoding="utf-8")


def test_the_generated_permission_documents_match_the_code():
    assert permission_docs.main(["--check"]) == 0, "regenerate: python -m PE.commerce.scripts.permission_docs"
    catalogue = (REPO / "docs" / "commerce" / "permission-catalogue.md").read_text(encoding="utf-8")
    for permission in perms.CATALOGUE:
        assert f"`{permission.key}`" in catalogue
    for method, path, _declared in perms.route_declarations(app):
        assert f"`{method} {path}`" in catalogue


# ----------------------------- the engine through the API -----------------------------

probe = APIRouter()


@probe.post("/shops/{shop_id}/c8-probe/price")
@declare("catalogue.listing.update", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def _probe_price(shop_id: str, body: dict, db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised)):
    """A stand-in for a sensitive shop operation: it 'performs' by committing the request's transaction."""
    ctx.attribute(listing="listing-1", price=body.get("price"))
    db.commit()
    return {"performed_by": ctx.authority.user_uuid, "role": ctx.authority.role, "price": body.get("price")}


probe_app = FastAPI()
for _router in (businesses_router, sellers_router, governance_router, probe):
    probe_app.include_router(_router, prefix="/api/v1")
perms.check_routes(probe_app)


@pytest.fixture
def client(db_session):
    def _override_db():
        yield db_session
    probe_app.dependency_overrides[get_db] = _override_db
    yield TestClient(probe_app, raise_server_exceptions=False)
    probe_app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    b = business(client, OWNER, "Engine Traders")
    s1 = shop(client, OWNER, "Engine One", b["business_id"])
    s2 = shop(client, OWNER, "Engine Two", b["business_id"], lat=-1.31)
    ids = {"business_id": b["business_id"], "shop1": s1["id"], "shop2": s2["id"]}
    ids["manager"] = member(client, OWNER, b["business_id"], MANAGER, "manager")["membership_id"]
    ids["catalogue"] = member(client, OWNER, b["business_id"], CATALOGUE, "staff", duty_profile="catalogue_assistant",
                              shop_id=s1["id"])["membership_id"]
    ids["sales"] = member(client, OWNER, b["business_id"], SALES, "staff", duty_profile="sales_assistant",
                          shop_id=s1["id"])["membership_id"]
    ids["shop2_manager"] = member(client, OWNER, b["business_id"], SHOP2_MANAGER, "manager",
                                  shop_id=s2["id"])["membership_id"]
    return ids


def _price(client, who, shop_id, price=1200, approval=None):
    headers = auth(who)
    if approval:
        headers[APPROVAL_HEADER] = approval
    return client.post(f"{API}/shops/{shop_id}/c8-probe/price", json={"price": price}, headers=headers)


def _decide(client, who, shop_id, approval_id, decision="approve", note=None):
    return client.post(f"{API}/shops/{shop_id}/approvals/{approval_id}/decide",
                       json={"decision": decision, "note": note}, headers=auth(who))


def _decisions(client, world, **params):
    r = client.get(f"{API}/businesses/{world['business_id']}/permission-decisions", params=params, headers=auth(OWNER))
    assert r.status_code == 200, r.text
    return [d for d in r.json()["decisions"] if d["permission"] == "catalogue.listing.update"]


def test_allowed_denied_by_role_under_the_safe_minimum(client, world):
    """Owner and Manager: allowed and attributed. Staff: denied — every duty profile's bundle is empty."""
    assert _price(client, OWNER, world["shop1"]).json() == {"performed_by": OWNER, "role": "owner", "price": 1200}
    assert _price(client, MANAGER, world["shop1"]).json()["role"] == "manager"
    for who in (CATALOGUE, SALES):
        r = _price(client, who, world["shop1"])
        assert r.status_code == 403 and r.json()["detail"] == {"code": "permission-denied",
                                                               "permission": "catalogue.listing.update"}
    r = _price(client, OUTSIDER, world["shop1"])
    assert r.status_code == 404 and code(r) == "not-found"
    rows = _decisions(client, world)
    assert sorted((d["actor_user_uuid"], d["actor_role"], d["outcome"], d["effect"]) for d in rows) == sorted([
        (OWNER, "owner", "allowed", "performed"), (MANAGER, "manager", "allowed", "performed"),
        (CATALOGUE, "staff", "denied", "refused"), (SALES, "staff", "denied", "refused")])
    assert {d["shop_id"] for d in rows} == {world["shop1"]}
    performed = [d for d in rows if d["effect"] == "performed"]
    assert all('"listing": "listing-1"' in d["detail"] for d in performed)
    assert all(d["approver_user_uuid"] is None and d["approval_id"] is None for d in rows)
    staff_row = next(d for d in rows if d["actor_user_uuid"] == CATALOGUE)
    assert staff_row["duty_profile"] == "catalogue_assistant" and staff_row["membership_id"] == world["catalogue"]


def test_a_manager_acts_within_the_scope_of_the_membership_only(client, world):
    """Operations 'within granted authority': the Manager of shop two is nobody in shop one."""
    assert _price(client, SHOP2_MANAGER, world["shop2"]).status_code == 200
    r = _price(client, SHOP2_MANAGER, world["shop1"])
    assert r.status_code == 404 and code(r) == "not-found"
    assert _price(client, MANAGER, world["shop2"]).status_code == 200          # the business-wide Manager: both


def test_staff_act_by_duty_profile_once_a_grid_names_the_bundle(client, world, grid):
    grid({"catalogue.listing.update": {"staff:catalogue_assistant": "allowed"}})
    assert _price(client, CATALOGUE, world["shop1"]).status_code == 200
    r = _price(client, SALES, world["shop1"])                                  # another profile: still denied
    assert r.status_code == 403 and code(r) == "permission-denied"
    assert _price(client, CATALOGUE, world["shop2"]).status_code == 404        # its membership names shop one
    mine = client.get(f"{API}/shops/{world['shop1']}/permissions/mine", headers=auth(CATALOGUE)).json()
    assert mine["permissions"]["catalogue.listing.update"] == "allowed"
    assert mine["permissions"]["catalogue.listing.delete"] == "denied"
    assert mine["role"] == "staff" and mine["duty_profile"] == "catalogue_assistant"
    assert "approved grid" in mine["policy"]


def test_permission_introspection(client, world):
    catalogue = client.get(f"{API}/permissions/catalogue", headers=auth(OUTSIDER)).json()
    assert [a["key"] for a in catalogue["areas"]] == list(perms.AREAS)
    assert catalogue["policy"] == perms.POLICY_SAFE_MINIMUM and catalogue["outcomes"] == list(perms.OUTCOMES)
    assert all(p["permissions"] == [] for p in catalogue["duty_profiles"]) and len(catalogue["duty_profiles"]) == 6
    listed = {p["key"]: p for a in catalogue["areas"] for p in a["permissions"]}
    assert set(listed) == set(perms.PERMISSIONS)
    assert listed["staff.manager.appoint"]["owner"] == "allowed" and listed["staff.manager.appoint"]["manager"] == "denied"
    assert set(listed["payments.refund.issue"]["staff"].values()) == {"denied"}
    # (pin moved by M10 / WP-C10: payments.refund.issue is in use since then — still denied to every role by this
    # engine; payments.settlement.manage is the financial write that is still only planned)
    assert listed["payments.refund.issue"]["planned"] is None and listed["payments.refund.issue"]["owner"] == "denied"
    assert listed["payments.refund.issue"]["manager"] == "denied"
    assert listed["payments.settlement.manage"]["planned"] == "WP-C10"
    owner = client.get(f"{API}/businesses/{world['business_id']}/permissions/mine", headers=auth(OWNER)).json()
    assert owner["role"] == "owner" and owner["membership_id"] is None and owner["shop_id"] is None
    assert owner["permissions"]["staff.manager.appoint"] == "allowed"
    assert owner["permissions"]["records.receipt.read"] == "allowed"
    # (pin extended by M10 / WP-C10: the payment permissions are in use and therefore listed — and the Owner, who
    # reads the finances read-only, is DENIED every one of them; the planned one is still not listed)
    payments = {k: v for k, v in owner["permissions"].items() if k.startswith("payments.")}
    assert len(payments) == 7 and set(payments.values()) == {"denied"} and "payments.settlement.manage" not in payments
    manager = client.get(f"{API}/shops/{world['shop1']}/permissions/mine", headers=auth(MANAGER)).json()
    assert manager["role"] == "manager" and manager["membership_id"] == world["manager"]
    assert manager["permissions"]["staff.approval.decide"] == "allowed"
    # OD-30 (decided 2026-12-08; until 2026-12-15 this pinned "denied", the superseded safe minimum): a Manager
    # manages Staff within its scope — and still appoints and removes no Manager, and reads no audit log
    assert manager["permissions"]["staff.staff.assign"] == "allowed"
    assert manager["permissions"]["staff.manager.appoint"] == manager["permissions"]["staff.manager.remove"] == "denied"
    assert manager["permissions"]["staff.audit.read"] == "denied"
    assert manager["permissions"]["records.receipt.read"] == "denied"
    staff = client.get(f"{API}/shops/{world['shop1']}/permissions/mine", headers=auth(SALES)).json()
    assert {k for k, v in staff["permissions"].items() if v != "denied"} == {
        "staff.approval.request", "staff.membership.read_own"}


# ----------------------------- AC-C8-7: approval -----------------------------

@pytest.fixture
def approval_grid(grid):
    grid({"catalogue.listing.update": {"staff:catalogue_assistant": "approval_required",
                                       "staff:sales_assistant": "approval_required",
                                       "manager": "approval_required"}})


def test_ac_c8_7_without_approval_the_action_is_refused_and_a_request_is_filed(client, world, approval_grid,
                                                                             db_session):
    r = _price(client, CATALOGUE, world["shop1"], price=999)
    assert r.status_code == 403, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "approval-required" and detail["permission"] == "catalogue.listing.update"
    approval_id = detail["approval_id"]
    rows = _decisions(client, world)
    assert [(d["outcome"], d["effect"], d["reason"]) for d in rows] == [("approval_required", "refused",
                                                                         "approval-required")]
    # the same attempt again: the same pending request — not a second one
    assert _price(client, CATALOGUE, world["shop1"], price=999).json()["detail"]["approval_id"] == approval_id
    assert _price(client, CATALOGUE, world["shop1"], price=1000).json()["detail"]["approval_id"] != approval_id
    db_session.expire_all()
    request = db_session.query(PermissionApproval).filter_by(id=approval_id).one()
    assert (request.state, request.requested_by, request.shop_id, request.permission) == (
        "pending", CATALOGUE, world["shop1"], "catalogue.listing.update")
    assert request.operation_ref == f"POST /api/v1/shops/{world['shop1']}/c8-probe/price"
    assert '"price":999' in request.operation_detail.replace(" ", "")        # what the SERVER saw, for the approver
    assert request.requested_membership_id == world["catalogue"] and request.decided_by is None
    # a made-up approval id is no approval
    r = _price(client, CATALOGUE, world["shop1"], price=999, approval="no-such-approval")
    assert r.status_code == 403 and code(r) == "approval-invalid"
    # a pending (undecided) request is no approval either
    r = _price(client, CATALOGUE, world["shop1"], price=999, approval=approval_id)
    assert r.status_code == 403 and code(r) == "approval-invalid"
    assert not [d for d in _decisions(client, world) if d["effect"] == "performed"]


def test_ac_c8_7_with_a_managers_approval_the_action_proceeds_and_both_persons_are_recorded(client, world,
                                                                                         approval_grid, db_session):
    approval_id = _price(client, CATALOGUE, world["shop1"], price=999).json()["detail"]["approval_id"]
    # the approver reads what was attempted
    seen = client.get(f"{API}/shops/{world['shop1']}/approvals/{approval_id}", headers=auth(MANAGER)).json()
    assert seen["state"] == "pending" and seen["requested_by"] == CATALOGUE and "999" in seen["operation_detail"]
    r = _decide(client, MANAGER, world["shop1"], approval_id, note="ok for today")
    assert r.status_code == 200, r.text
    decided = r.json()
    assert (decided["state"], decided["decided_by"], decided["decided_role"], decided["confirmation_method"]) == (
        "approved", MANAGER, "manager", "in_app")
    assert decided["decision_note"] == "ok for today" and decided["consumed_at"] is None

    r = _price(client, CATALOGUE, world["shop1"], price=999, approval=approval_id)
    assert r.status_code == 200 and r.json() == {"performed_by": CATALOGUE, "role": "staff", "price": 999}
    performed = [d for d in _decisions(client, world) if d["effect"] == "performed"]
    assert len(performed) == 1
    row = performed[0]
    assert (row["actor_user_uuid"], row["approver_user_uuid"], row["approval_id"]) == (CATALOGUE, MANAGER, approval_id)
    assert (row["outcome"], row["actor_role"], row["duty_profile"], row["shop_id"], row["permission"]) == (
        "approval_required", "staff", "catalogue_assistant", world["shop1"], "catalogue.listing.update")
    assert row["membership_id"] == world["catalogue"]
    # the approver's own decision is attributed as well
    every = client.get(f"{API}/businesses/{world['business_id']}/permission-decisions", headers=auth(OWNER)).json()
    decide_rows = [d for d in every["decisions"] if d["permission"] == "staff.approval.decide"]
    assert [(d["actor_user_uuid"], d["effect"]) for d in decide_rows] == [(MANAGER, "performed")]
    assert approval_id in decide_rows[0]["detail"]
    after = client.get(f"{API}/shops/{world['shop1']}/approvals/{approval_id}", headers=auth(CATALOGUE)).json()
    assert after["state"] == "used" and after["consumed_at"] is not None
    # used once
    r = _price(client, CATALOGUE, world["shop1"], price=999, approval=approval_id)
    assert r.status_code == 403 and code(r) == "approval-invalid"
    db_session.expire_all()
    assert db_session.query(PermissionDecision).filter_by(approval_id=approval_id).count() == 1


def test_ac_c8_7_the_owner_approves_too(client, world, approval_grid):
    approval_id = _price(client, SALES, world["shop1"]).json()["detail"]["approval_id"]
    decided = _decide(client, OWNER, world["shop1"], approval_id).json()
    assert (decided["state"], decided["decided_by"], decided["decided_role"]) == ("approved", OWNER, "owner")
    assert _price(client, SALES, world["shop1"], approval=approval_id).status_code == 200
    (row,) = [d for d in _decisions(client, world) if d["effect"] == "performed"]
    assert (row["actor_user_uuid"], row["approver_user_uuid"]) == (SALES, OWNER)


def test_ac_c8_7_an_approval_is_bound_to_the_person_the_shop_and_the_exact_operation(client, world, approval_grid):
    approval_id = _price(client, CATALOGUE, world["shop1"], price=999).json()["detail"]["approval_id"]
    assert _decide(client, MANAGER, world["shop1"], approval_id).status_code == 200
    # another amount; another person; the other shop (the Manager there, who needs approval as well)
    refused = [
        _price(client, CATALOGUE, world["shop1"], price=5, approval=approval_id),
        _price(client, SALES, world["shop1"], price=999, approval=approval_id),
        _price(client, MANAGER, world["shop2"], price=999, approval=approval_id),
    ]
    assert [(r.status_code, code(r)) for r in refused] == [(403, "approval-invalid")] * 3
    assert not [d for d in _decisions(client, world) if d["effect"] == "performed"]
    assert _price(client, CATALOGUE, world["shop1"], price=999, approval=approval_id).status_code == 200


def test_ac_c8_7_who_may_decide(client, world, approval_grid):
    """The Owner or a Manager whose membership covers the shop — never the requester, never Staff, never the
    Manager of another shop."""
    approval_id = _price(client, CATALOGUE, world["shop1"]).json()["detail"]["approval_id"]
    r = _decide(client, CATALOGUE, world["shop1"], approval_id)                 # the requester: Staff
    assert r.status_code == 403 and code(r) == "permission-denied"
    r = _decide(client, SALES, world["shop1"], approval_id)                     # a colleague: Staff
    assert r.status_code == 403 and code(r) == "permission-denied"
    r = _decide(client, SHOP2_MANAGER, world["shop1"], approval_id)             # the Manager of ANOTHER shop
    assert r.status_code == 404 and code(r) == "not-found"
    r = _decide(client, OUTSIDER, world["shop1"], approval_id)
    assert r.status_code == 404
    r = client.get(f"{API}/shops/{world['shop1']}/approvals/{approval_id}", headers=auth(SALES))
    assert r.status_code == 404                                                 # a colleague cannot even read it
    # a Manager who needs approval cannot approve their own request; the Owner can
    own = _price(client, MANAGER, world["shop1"], price=77).json()["detail"]["approval_id"]
    r = _decide(client, MANAGER, world["shop1"], own)
    assert r.status_code == 403 and code(r) == "self-approval"
    assert _price(client, MANAGER, world["shop1"], price=77, approval=own).status_code == 403
    assert _decide(client, OWNER, world["shop1"], own).status_code == 200
    assert _price(client, MANAGER, world["shop1"], price=77, approval=own).status_code == 200
    # decided once
    assert _decide(client, OWNER, world["shop1"], approval_id).status_code == 200
    r = _decide(client, MANAGER, world["shop1"], approval_id, decision="reject")
    assert r.status_code == 409 and code(r) == "approval-not-pending"


def test_ac_c8_7_rejected_cancelled_expired_and_voided_approvals_open_nothing(client, world, approval_grid,
                                                                            monkeypatch):
    rejected = _price(client, CATALOGUE, world["shop1"], price=1).json()["detail"]["approval_id"]
    assert _decide(client, MANAGER, world["shop1"], rejected, decision="reject").json()["state"] == "rejected"
    assert code(_price(client, CATALOGUE, world["shop1"], price=1, approval=rejected)) == "approval-invalid"

    cancelled = _price(client, CATALOGUE, world["shop1"], price=2).json()["detail"]["approval_id"]
    r = client.post(f"{API}/shops/{world['shop1']}/approvals/{cancelled}/cancel", headers=auth(SALES))
    assert r.status_code == 404                                                # only the requester cancels
    r = client.post(f"{API}/shops/{world['shop1']}/approvals/{cancelled}/cancel", headers=auth(CATALOGUE))
    assert r.status_code == 200 and r.json()["state"] == "cancelled"
    r = _decide(client, MANAGER, world["shop1"], cancelled)
    assert r.status_code == 409 and code(r) == "approval-not-pending"

    # voided: the approver is removed before the approval was used (safe minimum awaiting OD-30)
    voided = _price(client, CATALOGUE, world["shop1"], price=3).json()["detail"]["approval_id"]
    assert _decide(client, MANAGER, world["shop1"], voided).status_code == 200
    r = client.post(f"{API}/businesses/{world['business_id']}/members/{world['manager']}/revoke",
                    json={"reason": "removed"}, headers=auth(OWNER))
    assert r.status_code == 200
    assert code(_price(client, CATALOGUE, world["shop1"], price=3, approval=voided)) == "approval-invalid"
    state = client.get(f"{API}/shops/{world['shop1']}/approvals/{voided}", headers=auth(OWNER)).json()["state"]
    assert state == "voided"

    # expired: approved, then not used in time
    expired = _price(client, CATALOGUE, world["shop1"], price=4).json()["detail"]["approval_id"]
    assert _decide(client, OWNER, world["shop1"], expired).status_code == 200
    later = datetime.now(timezone.utc) + timedelta(hours=2)
    monkeypatch.setattr(authorisation, "utcnow", lambda: later)
    assert code(_price(client, CATALOGUE, world["shop1"], price=4, approval=expired)) == "approval-invalid"
    assert client.get(f"{API}/shops/{world['shop1']}/approvals/{expired}",
                      headers=auth(OWNER)).json()["state"] == "expired"
    assert not [d for d in _decisions(client, world) if d["effect"] == "performed"]


def test_ac_c8_7_a_request_past_its_time_cannot_be_approved(client, world, approval_grid, monkeypatch):
    approval_id = _price(client, CATALOGUE, world["shop1"]).json()["detail"]["approval_id"]
    later = datetime.now(timezone.utc) + timedelta(hours=2)
    monkeypatch.setattr(authorisation, "utcnow", lambda: later)
    r = _decide(client, OWNER, world["shop1"], approval_id)
    assert r.status_code == 410 and code(r) == "approval-expired"


def test_who_sees_which_approval_requests(client, world, approval_grid):
    mine = _price(client, CATALOGUE, world["shop1"], price=10).json()["detail"]["approval_id"]
    other = _price(client, SALES, world["shop1"], price=11).json()["detail"]["approval_id"]

    def listed(who, shop="shop1", **params):
        r = client.get(f"{API}/shops/{world[shop]}/approvals", params=params, headers=auth(who))
        assert r.status_code == 200, r.text
        return {a["approval_id"] for a in r.json()["approvals"]}

    assert listed(MANAGER) == listed(OWNER) == {mine, other}
    assert listed(CATALOGUE) == {mine} and listed(SALES) == {other}
    assert listed(MANAGER, mine="true") == set()
    assert listed(MANAGER, state="pending") == {mine, other} and listed(MANAGER, state="approved") == set()
    assert listed(SHOP2_MANAGER, shop="shop2") == set()                       # another shop: nothing of shop one
    assert client.get(f"{API}/shops/{world['shop1']}/approvals", headers=auth(SHOP2_MANAGER)).status_code == 404


def test_the_database_refuses_a_decision_that_claims_an_approval_it_does_not_have(client, world, approval_grid,
                                                                               db_session):
    """Direct SQL, bypassing the service: a 'performed with approval' row must name a valid approval of that action
    by that person — and an approval-required action cannot be recorded as performed without one."""
    approval_id = _price(client, CATALOGUE, world["shop1"], price=999).json()["detail"]["approval_id"]
    ref = f"POST /api/v1/shops/{world['shop1']}/c8-probe/price"
    insert = ("INSERT INTO permission_decisions (id, created_at, actor_user_uuid, actor_role, business_id, shop_id, "
              "permission, outcome, effect, operation_ref, approval_id, approver_user_uuid) VALUES (:id, "
              "CURRENT_TIMESTAMP, :actor, 'staff', :b, :s, 'catalogue.listing.update', 'approval_required', "
              "'performed', :ref, :approval, :approver)")
    base = {"id": "forged", "actor": CATALOGUE, "b": world["business_id"], "s": world["shop1"], "ref": ref}
    attempts = [
        {"approval": None, "approver": None},                    # no approval at all
        {"approval": approval_id, "approver": MANAGER},          # the request is still pending
        {"approval": "no-such", "approver": MANAGER},
    ]
    for extra in attempts:
        with pytest.raises(DBAPIError):
            db_session.execute(text(insert), {**base, **extra})
            db_session.commit()
        db_session.rollback()
    assert _decide(client, MANAGER, world["shop1"], approval_id).status_code == 200
    for extra in ({"approval": approval_id, "approver": OWNER},           # not the person who approved
                  {"approval": approval_id, "approver": MANAGER, "actor": SALES},     # not the person it was for
                  {"approval": approval_id, "approver": MANAGER, "ref": "POST /something/else"}):
        with pytest.raises(DBAPIError):
            db_session.execute(text(insert), {**base, **extra})
            db_session.commit()
        db_session.rollback()
    assert db_session.query(PermissionDecision).filter_by(id="forged").count() == 0


def test_a_pin_is_not_built_the_only_confirmation_is_in_app(client, world, approval_grid, db_session):
    approval_id = _price(client, CATALOGUE, world["shop1"]).json()["detail"]["approval_id"]
    with pytest.raises(DBAPIError):
        db_session.execute(text("UPDATE permission_approvals SET confirmation_method = 'pin' WHERE id = :id"),
                           {"id": approval_id})
        db_session.commit()
    db_session.rollback()


def test_the_service_authorises_without_the_http_layer(db_session, client, world, approval_grid):
    """services/authorisation.py is the engine: a later package calls it for an operation of its own."""
    authority = memberships.shop_authority(db_session, CATALOGUE, world["shop1"])
    assert (authority.role, authority.duty_profile, authority.membership_id) == (
        "staff", "catalogue_assistant", world["catalogue"])
    digest = authorisation.operation_digest("POST", "/x", "", b"{}")
    with pytest.raises(authorisation.Refused) as exc:
        authorisation.authorise(db_session, authority, "catalogue.listing.update", operation_ref="op:x", digest=digest)
    assert exc.value.detail == "approval-required" and exc.value.approval_id
    with pytest.raises(authorisation.Refused) as denied:
        authorisation.authorise(db_session, authority, "staff.manager.appoint", operation_ref="op:y", digest=digest)
    assert denied.value.detail == "permission-denied"
    assert authorisation.authorise(db_session, authority, "staff.membership.read_own", operation_ref="op:z") is None
    assert memberships.shop_authority(db_session, CATALOGUE, world["shop2"]) is None
    assert memberships.shop_authority(db_session, OUTSIDER, world["shop1"]) is None
    assert memberships.shop_authority(db_session, OWNER, "no-such-shop") is None
    db_session.rollback()


def test_make_client_helper_is_the_real_application(db_session):
    """(The other WP-C8 suites drive the real application; this file drives the probe application.)"""
    real = make_client(db_session)
    assert real.get(f"{API}/permissions/catalogue", headers=auth(OUTSIDER)).status_code == 200
    app.dependency_overrides.clear()
