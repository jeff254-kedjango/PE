"""M9 / WP-C9 — AC-C9-5: the permission matrix over ALL operations of this package.

"All operations" is the route table, not a list kept by hand: every route of the four M9 routers that declares a
business permission (``@declare(<key>, binding=MEMBERSHIP, …)``) must have a probe below — a route added later
without one fails ``test_every_m9_operation_has_a_probe``.

  1. PRODUCTION POLICY (the WP-C8 safe minimum, in force): every duty-profile bundle is EMPTY, so a Staff member —
     of any of the six duty profiles, shop-scoped or business-wide — is REFUSED every M9 operation
     (403 ``permission-denied``, naming the permission). Nothing is changed by a refused request.
  2. THE ENGINE ALLOWS WHAT A GRID GRANTS: under a TEST-ONLY synthetic grid (never the proposal, never policy —
     applied for the test and removed), a Staff member whose duty profile the grid names runs each operation
     successfully; a Staff member of another duty profile is still refused.
  3. THE FIXTURE IS NOT PRODUCTION POLICY: no grid is in force outside the test, the bundles are empty, no grid file
     is configured, and the proposal document is refused by the loader.
  4. MANAGERS ARE LIMITED TO THEIR SCOPE: a Manager runs every operation in its own shop / business; the Manager of
     another branch gets the uniform 404 on a shop route (403 on a business-level route: it is a member, but not
     business-wide); a Manager of another business gets 404 everywhere.

Runs on SQLite and on PostgreSQL (restricted runtime role, production row-level security).
"""
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from PE.commerce.core import permissions as perms
from PE.commerce.core.config import settings
from PE.commerce.main import app
from PE.commerce.models.governance import PermissionDecision

from .governance_support import API, auth, business, member, shop
from .operations_support import ops_client, add_variant, basket_put, build_world, checkout, create_item, key, ok
from .route_inventory import api_routes

M9_ROUTERS = ("PE.commerce.routers.branches", "PE.commerce.routers.catalogue", "PE.commerce.routers.inventory",
              "PE.commerce.routers.baskets")
# the planned WP-C9 keys this package activated, and the one it added
M9_KEYS = {"shop_profile.hours.manage", "shop_profile.settings.manage", "shop_profile.profile.update",
           "catalogue.variant.manage", "catalogue.discount.manage", "catalogue.publish",
           "inventory.transfer.manage", "inventory.supplier.manage", "sales.basket.manage",
           "sales.fulfilment.update"}
REPO = Path(__file__).resolve().parents[2]
P = "/api/v1"
S, B = P + "/shops/{shop_id}", P + "/businesses/{business_id}"


def _m9_operations():
    """[(method, template, Declared)] of every membership-bound route of the M9 routers."""
    out = []
    for methods, path, dependant in api_routes(app):
        if dependant.call.__module__ in M9_ROUTERS:
            declared = perms.declared_of(dependant.call)
            if declared.binding == perms.MEMBERSHIP:
                out += [(m, path, declared) for m in sorted(methods)]
    return sorted(out, key=lambda r: (r[1], r[0]))


# ----------------------------- one valid request per operation -----------------------------
# probe(client, w) → (path values, json body | None, extra headers, success status). A probe prepares what its
# operation needs (as the Owner / a customer) and returns a request that SUCCEEDS for a caller who is allowed.

def _draft(client, w):
    return create_item(client, w["owner"], w["a"], "Probe draft", price_cents=1000, stock_qty=2, publish=False)["id"]


def _published(client, w):
    return create_item(client, w["owner"], w["a"], "Probe item", price_cents=1000, stock_qty=5)["id"]


def _with_variant(client, w, stock=0):
    item = _draft(client, w)
    item = add_variant(client, w["owner"], w["a"], item, "One", price_cents=900, stock_qty=stock)
    return item["id"], item["variants"][0]["id"]


def _offer(client, w):
    return ok(client.post(f"{API}/shops/{w['a']}/offers", headers=auth(w["owner"]), json={
        "name": "Probe", "kind": "percent", "percent_off": 5,
        "ends_at": (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()}), 201)["id"]


def _supplier(client, w, n=[0]):
    n[0] += 1
    return ok(client.post(f"{API}/businesses/{w['business_id']}/suppliers", headers=auth(w["owner"]),
                          json={"name": f"Probe supplier {n[0]}"}), 201)["id"]


def _supplier_price(client, w):
    supplier = _supplier(client, w)
    got = ok(client.put(f"{API}/businesses/{w['business_id']}/suppliers/{supplier}/prices", headers=auth(w["owner"]),
                        json={"listing_id": w["item"], "cost_cents": 100}))
    return supplier, got["prices"][0]["id"]


def _basket(client, w, n=[0]):
    n[0] += 1
    return basket_put(client, f"op-probe-customer-{n[0]}", w["a"], w["item"], 1)["basket_id"]


def _order(client, w, n=[0]):
    n[0] += 1
    who = f"op-probe-buyer-{n[0]}"
    basket_put(client, who, w["a"], w["item"], 1)
    return checkout(client, who, w["a"]).json()["id"]


def _exception_date(client, w, n=[0]):
    n[0] += 1
    day = f"2027-01-{n[0]:02d}"
    ok(client.put(f"{API}/shops/{w['a']}/hours/exceptions/{day}", json={"closed": True}, headers=auth(w["owner"])))
    return day


PROBES = {
    ("GET", S + "/branch"): lambda c, w: ({}, None, {}, 200),
    ("PATCH", S + "/branch/profile"): lambda c, w: ({}, {"description": "probed"}, {}, 200),
    ("PATCH", S + "/branch/location"): lambda c, w: ({}, {"entrance": "North gate"}, {}, 200),
    ("PATCH", S + "/settings"): lambda c, w: ({}, {"preparation_minutes": 15}, {}, 200),
    ("PUT", S + "/hours"): lambda c, w: ({}, {"weekly": [{"weekday": 0, "opens": "08:00", "closes": "17:00"}]}, {},
                                         200),
    ("PUT", S + "/hours/exceptions/{on_date}"): lambda c, w: ({"on_date": "2026-12-25"}, {"closed": True}, {}, 200),
    ("DELETE", S + "/hours/exceptions/{on_date}"): lambda c, w: ({"on_date": _exception_date(c, w)}, None, {}, 204),
    ("GET", S + "/catalogue"): lambda c, w: ({}, None, {}, 200),
    ("POST", S + "/catalogue/items"): lambda c, w: ({}, {"title": "By probe", "price_cents": 500}, {}, 201),
    ("GET", S + "/catalogue/items/{listing_id}"): lambda c, w: ({"listing_id": w["item"]}, None, {}, 200),
    ("PATCH", S + "/catalogue/items/{listing_id}"): lambda c, w: ({"listing_id": w["item"]},
                                                                  {"description": "probed"}, {}, 200),
    ("POST", S + "/catalogue/items/{listing_id}/publish"): lambda c, w: ({"listing_id": _draft(c, w)}, {}, {}, 200),
    ("POST", S + "/catalogue/items/{listing_id}/withdraw"): lambda c, w: ({"listing_id": _published(c, w)},
                                                                         {"reason": "probe"}, {}, 200),
    ("POST", S + "/catalogue/items/{listing_id}/variants"): lambda c, w: (
        {"listing_id": _draft(c, w)}, {"name": "Probe variant", "price_cents": 700}, {}, 201),
    ("PATCH", S + "/catalogue/items/{listing_id}/variants/{variant_id}"): lambda c, w: (
        dict(zip(("listing_id", "variant_id"), _with_variant(c, w))), {"price_cents": 800}, {}, 200),
    ("DELETE", S + "/catalogue/items/{listing_id}/variants/{variant_id}"): lambda c, w: (
        dict(zip(("listing_id", "variant_id"), _with_variant(c, w))), None, {}, 200),
    ("GET", S + "/offers"): lambda c, w: ({}, None, {}, 200),
    ("POST", S + "/offers"): lambda c, w: ({}, {"name": "Probe", "kind": "amount", "amount_off_cents": 10, "ends_at": (
        datetime.now(timezone.utc) + timedelta(days=3)).isoformat()}, {}, 201),
    ("PATCH", S + "/offers/{offer_id}"): lambda c, w: ({"offer_id": _offer(c, w)}, {"name": "Renamed"}, {}, 200),
    ("POST", S + "/offers/{offer_id}/end"): lambda c, w: ({"offer_id": _offer(c, w)}, None, {}, 200),
    ("GET", S + "/inventory"): lambda c, w: ({}, None, {}, 200),
    ("GET", S + "/inventory/ledger"): lambda c, w: ({}, None, {}, 200),
    ("POST", S + "/inventory/adjustments"): lambda c, w: (
        {}, {"listing_id": w["item"], "delta": 1, "reason": "found"}, key(), 201),
    ("GET", S + "/inventory/transfers"): lambda c, w: ({}, None, {}, 200),
    ("POST", S + "/inventory/transfers"): lambda c, w: ({}, {
        "from": {"listing_id": w["item"]}, "to": {"shop_id": w["b"], "listing_id": w["item_b"]}, "quantity": 1},
        key(), 201),
    ("GET", B + "/suppliers"): lambda c, w: ({}, None, {}, 200),
    ("POST", B + "/suppliers"): lambda c, w: ({}, {"name": f"New supplier {key()['Idempotency-Key'][-6:]}"}, {}, 201),
    ("GET", B + "/suppliers/{supplier_id}"): lambda c, w: ({"supplier_id": _supplier(c, w)}, None, {}, 200),
    ("PATCH", B + "/suppliers/{supplier_id}"): lambda c, w: ({"supplier_id": _supplier(c, w)}, {"notes": "probed"},
                                                             {}, 200),
    ("PUT", B + "/suppliers/{supplier_id}/prices"): lambda c, w: (
        {"supplier_id": _supplier(c, w)}, {"listing_id": w["item"], "cost_cents": 250}, {}, 200),
    ("DELETE", B + "/suppliers/{supplier_id}/prices/{price_id}"): lambda c, w: (
        dict(zip(("supplier_id", "price_id"), _supplier_price(c, w))), None, {}, 204),
    ("GET", S + "/baskets"): lambda c, w: ({}, None, {}, 200),
    ("GET", S + "/baskets/{basket_id}"): lambda c, w: ({"basket_id": _basket(c, w)}, None, {}, 200),
    ("PUT", S + "/baskets/{basket_id}/items"): lambda c, w: (
        {"basket_id": _basket(c, w)}, {"listing_id": w["item"], "quantity": 2}, {}, 200),
    ("GET", S + "/shop-orders"): lambda c, w: ({}, None, {}, 200),
    ("GET", S + "/shop-orders/{shop_order_id}"): lambda c, w: ({"shop_order_id": _order(c, w)}, None, {}, 200),
    ("POST", S + "/shop-orders/{shop_order_id}/fulfilment"): lambda c, w: (
        {"shop_order_id": _order(c, w)}, {"to": "accepted"}, {}, 200),
    ("POST", S + "/shop-orders/{shop_order_id}/cancel"): lambda c, w: (
        {"shop_order_id": _order(c, w)}, {"reason": "probe cancellation"}, {}, 200),
    ("POST", S + "/shop-orders/{shop_order_id}/notes"): lambda c, w: (
        {"shop_order_id": _order(c, w)}, {"note": "probe note"}, {}, 200),
}


def _prepare(client, w, method, template):
    values, body, headers, status = PROBES[(method, template)](client, w)
    values = {"shop_id": w["a"], "business_id": w["business_id"], **values}
    url = template
    for name in re.findall(r"{(\w+)}", template):
        url = url.replace("{" + name + "}", values[name])
    return url, body, headers, status


def _send(client, who, method, url, body, headers):
    kwargs = {"headers": {**auth(who), **headers}}
    if body is not None:
        kwargs["json"] = body
    return client.request(method, url, **kwargs)


def _detail(response):
    detail = response.json().get("detail") if response.content else None
    return detail if isinstance(detail, dict) else {"code": detail}


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()
    perms.apply_grid(None)


@pytest.fixture
def world(client):
    w = build_world(client, "op")
    w["item"] = create_item(client, w["owner"], w["a"], "Probe stock", price_cents=2000, stock_qty=500)["id"]
    w["item_b"] = create_item(client, w["owner"], w["b"], "Probe stock B", price_cents=2000, stock_qty=5)["id"]
    # one Staff member of branch A per duty profile, and one business-wide Staff member
    w["staff"] = {}
    for profile in perms.DUTY_PROFILES:
        who = f"op-staff-{profile.replace('_', '-')}"
        member(client, w["owner"], w["business_id"], who, "staff", duty_profile=profile, shop_id=w["a"])
        w["staff"][profile] = who
    w["staff_wide"] = "op-staff-business-wide"
    member(client, w["owner"], w["business_id"], w["staff_wide"], "staff", duty_profile="stock_assistant")
    # a Manager of ANOTHER business
    other = business(client, "op-other-owner", "Other business")["business_id"]
    shop(client, "op-other-owner", "Other shop", other)
    w["foreign_manager"] = "op-foreign-manager"
    member(client, "op-other-owner", other, w["foreign_manager"], "manager")
    return w


@pytest.fixture
def grid():
    """A SYNTHETIC grid, for the test only — never the proposal, never policy (as tests/test_permission_engine.py)."""
    def apply(outcomes):
        perms.apply_grid(perms.validate_grid({"approval_reference": "TEST-ONLY synthetic grid (AC-C9-5)",
                                              "grid": outcomes}))
    yield apply
    perms.apply_grid(None)


# ----------------------------- the inventory of operations -----------------------------

def test_every_m9_operation_has_a_probe_and_declares_an_operation_permission():
    operations = _m9_operations()
    assert len(operations) >= 39
    assert {(m, t) for m, t, _d in operations} == set(PROBES), "an M9 operation without a probe (or a stale probe)"
    used = {d.permission for _m, _t, d in operations}
    assert M9_KEYS <= used, f"an M9 permission is declared by no route: {sorted(M9_KEYS - used)}"
    for method, template, declared in operations:
        entry = perms.PERMISSIONS[declared.permission]
        where = f"{method} {template} ({declared.permission})"
        assert entry.kind == perms.OPERATION and not entry.planned, where        # nothing financial, nothing planned
        assert declared.scope == (perms.SCOPE_BUSINESS if "{business_id}" in template else perms.SCOPE_SHOP), where
    # the safe minimum of each: Owner and Manager allowed, every Staff duty profile denied
    for key_ in sorted(used):
        assert perms.evaluate(key_, "owner") == perms.evaluate(key_, "manager") == "allowed", key_
        assert {perms.evaluate(key_, "staff", p) for p in perms.DUTY_PROFILES} == {"denied"}, key_
    # nothing of M9 is a financial permission, and the financial ones stay denied for everybody
    for entry in perms.CATALOGUE:
        if entry.kind == perms.FINANCIAL_WRITE:
            assert {perms.evaluate(entry.key, r, "cashier") for r in perms.ROLES} == {"denied"}, entry.key
            # (pin extended by M10 / WP-C10: financial writes are in use since then — by FINANCIAL-bound routes
            # only, never by a membership-bound M9 route: no M9 operation declares one)
            assert entry.planned or entry.key in perms.FINANCIAL_BOUND, entry.key
            assert entry.key not in used, f"{entry.key}: a financial write is declared by an M9 operation"


# ----------------------------- 1. production: Staff are refused every operation -----------------------------

def test_ac_c9_5_staff_are_refused_every_m9_operation_under_the_production_safe_minimum(client, world, db_session):
    w = world
    assert perms.grid_in_force() is None and perms.policy_label() == perms.POLICY_SAFE_MINIMUM
    staff = [*w["staff"].values(), w["staff_wide"]]
    assert len(staff) == 7
    before = _fingerprint(db_session)
    refused = 0
    for method, template, declared in _m9_operations():
        url, body, headers, _status = _prepare(client, w, method, template)
        fingerprint = _fingerprint(db_session)
        for who in staff:
            r = _send(client, who, method, url, body, headers)
            assert r.status_code == 403 and _detail(r) == {
                "code": "permission-denied", "permission": declared.permission}, (
                f"{who} {method} {template}: {r.status_code} {r.text[:200]}")
            refused += 1
        assert _fingerprint(db_session) == fingerprint, f"{method} {template}: a refused request changed something"
    assert refused == 7 * len(PROBES)
    assert before.keys() == _fingerprint(db_session).keys()
    # every refusal is in the decision log: who, which permission, denied, refused
    rows = db_session.query(PermissionDecision).filter(PermissionDecision.actor_role == "staff").all()
    db_session.rollback()
    assert len(rows) == refused and {(r.outcome, r.effect) for r in rows} == {("denied", "refused")}
    assert {r.actor_user_uuid for r in rows} == set(staff)


def _fingerprint(db_session) -> dict:
    """Row counts and stock of everything an M9 operation writes (the attribution log aside)."""
    from sqlalchemy import text
    db_session.rollback()
    out = {}
    for table in ("listings", "listing_variants", "catalogue_events", "offers", "inventory_ledger", "suppliers",
                  "supplier_prices", "stock_transfers", "baskets", "basket_lines", "shop_orders", "shop_order_lines",
                  "shop_order_events", "shop_settings", "shop_opening_hours", "shop_hours_exceptions"):
        out[table] = db_session.execute(text(f"SELECT count(*) FROM {table}")).scalar()
    out["stock"] = db_session.execute(text("SELECT coalesce(sum(stock_qty), 0) FROM listings")).scalar()
    out["shops"] = sorted(tuple(str(v) for v in r) for r in db_session.execute(text(
        "SELECT id, name, description, entrance FROM shops")))
    out["orders"] = sorted(tuple(r) for r in db_session.execute(text(
        "SELECT id, fulfilment_status, version FROM shop_orders")))
    db_session.rollback()
    return out


# ----------------------------- 2. the engine allows each operation when a grid grants it ---------------------

def test_ac_c9_5_each_operation_is_allowed_for_staff_when_a_test_only_grid_grants_it(client, world, grid):
    w = world
    operations = _m9_operations()
    granted, bystander = w["staff_wide"], w["staff"]["cashier"]              # stock_assistant vs cashier
    grid({key_: {"staff:stock_assistant": "allowed"} for key_ in {d.permission for _m, _t, d in operations}})
    assert "approved grid" in perms.policy_label()
    for method, template, declared in operations:
        url, body, headers, status = _prepare(client, w, method, template)
        r = _send(client, bystander, method, url, body, headers)            # another duty profile: still refused
        if "{business_id}" in template:
            assert r.status_code == 403, f"{bystander} {method} {template}: {r.status_code}"
        else:
            assert r.status_code == 403 and _detail(r)["code"] == "permission-denied", (
                f"{bystander} {method} {template}: {r.status_code} {r.text[:200]}")
        r = _send(client, granted, method, url, body, headers)
        assert r.status_code == status, f"{granted} {method} {template}: {r.status_code} {r.text[:300]}"
    mine = ok(client.get(f"{API}/shops/{w['a']}/permissions/mine", headers=auth(granted)))
    assert mine["role"] == "staff" and all(mine["permissions"][k] == "allowed" for k in M9_KEYS)
    assert "approved grid" in mine["policy"]
    # the grid gave nothing financial and nothing of governance
    assert mine["permissions"]["staff.manager.appoint"] == "denied"
    assert mine["permissions"]["records.receipt.read"] == "denied"


# ----------------------------- 3. the fixture is not production policy -----------------------------

def test_ac_c9_5_the_test_grid_is_not_loaded_in_production():
    assert perms.grid_in_force() is None                                    # nothing left in force by any test
    assert all(bundle == frozenset() for bundle in perms.PROFILE_BUNDLES.values())
    assert settings.commerce_permission_grid_file.strip() == ""            # no grid file is configured
    # the only grid document in the repository is the PROPOSAL — marked NOT POLICY and refused by the loader
    proposal = REPO / "docs" / "commerce" / "permission-grid-proposal.json"
    with pytest.raises(perms.GridError):
        perms.load_grid_file(str(proposal))
    assert "NOT POLICY" in (REPO / "docs" / "commerce" / "permission-grid-proposal.md").read_text(encoding="utf-8")
    # the synthetic grid of this suite lives in the tests only: no module of the service applies a grid but the
    # start-up loader of an Owner-approved file (main.py)
    offenders = []
    for path in (REPO / "commerce").rglob("*.py"):
        rel = path.relative_to(REPO / "commerce").as_posix()
        if rel.startswith("tests/") or rel in ("main.py", "core/permissions.py"):
            continue
        if re.search(r"apply_grid\(|TEST-ONLY", path.read_text(encoding="utf-8")):
            offenders.append(rel)
    assert offenders == []
    # every M9 operation is a proposal entry for OD-29 — still unapproved
    from PE.commerce.scripts import permission_docs
    document = permission_docs.proposal_document()
    assert document["status"].startswith("PROPOSAL") and document["approval_reference"] == ""
    assert M9_KEYS <= set(document["grid"]), sorted(M9_KEYS - set(document["grid"]))


# ----------------------------- 4. Managers: their own scope only -----------------------------

def test_ac_c9_5_a_manager_runs_every_operation_in_its_own_scope_and_none_outside(client, world):
    w = world
    assert perms.grid_in_force() is None
    for method, template, declared in _m9_operations():
        url, body, headers, status = _prepare(client, w, method, template)
        where = f"{method} {template}"
        # a Manager of ANOTHER BUSINESS: the uniform 404 — this business may as well not exist
        r = _send(client, w["foreign_manager"], method, url, body, headers)
        assert r.status_code == 404 and _detail(r) == {"code": "not-found"}, f"foreign {where}: {r.text[:200]}"
        # the Manager of branch B, aimed at branch A
        r = _send(client, w["manager_b"], method, url, body, headers)
        if "{business_id}" in template:
            assert r.status_code == 403 and _detail(r).get("reason") == "business-wide-membership-required", where
        else:
            assert r.status_code == 404 and _detail(r) == {"code": "not-found"}, f"manager_b {where}: {r.text[:200]}"
        # a customer / outsider: 404
        r = _send(client, w["outsider"], method, url, body, headers)
        assert r.status_code == 404 and _detail(r) == {"code": "not-found"}, f"outsider {where}"
        # the business-wide Manager: allowed (the safe minimum: operations within the membership's scope)
        r = _send(client, w["manager"], method, url, body, headers)
        assert r.status_code == status, f"manager {where}: {r.status_code} {r.text[:300]}"
    # the Manager of branch A runs branch A's shop operations, and is refused the transfer INTO branch B
    url, body, headers, status = _prepare(client, w, "PATCH", S + "/settings")
    assert _send(client, w["manager_a"], "PATCH", url, body, headers).status_code == 200
    url, body, headers, _status = _prepare(client, w, "POST", S + "/inventory/transfers")
    r = _send(client, w["manager_a"], "POST", url, body, headers)
    assert r.status_code == 404 and _detail(r) == {"code": "not-found"}
