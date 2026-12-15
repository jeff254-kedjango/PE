"""AC-C8-5 — a membership revoked or ended mid-session is refused on the NEXT request (≤ 1 request), while the
Weespas session stays valid.

The Weespas session authority here is a REAL HTTP server on a local port (tests/test_session_authority.py) that
answers "active" for every token throughout: the person's session is never revoked, their token never changes. What
ends is their MEMBERSHIP — and the very next request with the same token is refused for the shop, while the same
token keeps working for what the person still is (a signed-in Weespas person: their own records, discovery).

(The database half — an open transaction's next statement — is tests/test_governance_isolation_postgres.py.)
Runs on SQLite and on PostgreSQL as the restricted runtime role.
"""
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from PE.commerce.core.config import settings
from PE.commerce.core.database import get_db
from PE.commerce.main import app
from PE.commerce.services import memberships, session_authority

from .governance_support import API, code
from .test_session_authority import SECRET, Authority, _token

OWNER, MANAGER, STAFF = "rev-owner", "rev-manager", "rev-staff"


@pytest.fixture
def weespas(monkeypatch, db_session):
    a = Authority()
    monkeypatch.setattr(settings, "session_authority_mode", "required")
    monkeypatch.setattr(settings, "weespas_authority_url", a.url)
    monkeypatch.setattr(settings, "weespas_introspection_secret", SECRET)
    monkeypatch.setattr(settings, "session_authority_timeout_s", 2.0)
    monkeypatch.setattr(settings, "session_authority_connect_timeout_s", 2.0)
    monkeypatch.setattr(session_authority, "_local", threading.local())

    def _override():
        yield db_session
    app.dependency_overrides.clear()
    app.dependency_overrides[get_db] = _override
    yield a
    app.dependency_overrides.clear()
    a.close()
    monkeypatch.setattr(session_authority, "_local", threading.local())


@pytest.fixture
def client(weespas):
    return TestClient(app, raise_server_exceptions=False)


def _h(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def shop(client):
    """A business with one shop; a Manager and a Staff member, each holding ONE token for the whole test."""
    tokens = {who: _token(sub=who, sid=f"sid-{who}", exp_min=30) for who in (OWNER, MANAGER, STAFF)}
    r = client.post(f"{API}/businesses", json={"trading_name": "Revocation Traders"}, headers=_h(tokens[OWNER]))
    assert r.status_code == 201, r.text
    business_id = r.json()["business_id"]
    r = client.post(f"{API}/shops", headers=_h(tokens[OWNER]),
                    json={"name": "Rev One", "display_name": "R", "lat": -1.29, "lng": 36.82,
                          "business_id": business_id})
    assert r.status_code == 201, r.text
    out = {"business_id": business_id, "shop_id": r.json()["id"], "tokens": tokens}
    for who, role, profile, ends in ((MANAGER, "manager", None, None),
                                     (STAFF, "staff", "cashier", datetime.now(timezone.utc) + timedelta(days=5))):
        body = {"invitee_user_uuid": who, "role": role, "shop_id": out["shop_id"]}
        if profile:
            body["duty_profile"] = profile
        if ends:
            body["membership_ends_at"] = ends.isoformat()
        r = client.post(f"{API}/businesses/{business_id}/invitations", json=body, headers=_h(tokens[OWNER]))
        assert r.status_code == 201, r.text
        r = client.post(f"{API}/me/invitations/{r.json()['invitation_id']}/accept", headers=_h(tokens[who]))
        assert r.status_code == 201, r.text
        out[who] = r.json()["membership_id"]
        out[f"{who}-ends"] = ends
    return out


def _shop_requests(client, shop, token):
    return [client.get(f"{API}/shops/{shop['shop_id']}/permissions/mine", headers=_h(token)),
            client.get(f"{API}/shops/{shop['shop_id']}/approvals", headers=_h(token)),
            client.get(f"{API}/businesses/{shop['business_id']}/permissions/mine", headers=_h(token))]


def test_ac_c8_5_a_revoked_membership_is_refused_on_the_next_request_while_the_session_stays_valid(client, weespas,
                                                                                                 shop):
    token = shop["tokens"][MANAGER]
    assert [r.status_code for r in _shop_requests(client, shop, token)] == [200, 200, 200]
    calls_before = len(weespas.calls)

    r = client.post(f"{API}/businesses/{shop['business_id']}/members/{shop[MANAGER]}/revoke",
                    json={"reason": "removed mid-session"}, headers=_h(shop["tokens"][OWNER]))
    assert r.status_code == 200 and r.json()["state"] == "revoked"

    # the VERY NEXT request of the removed Manager, same token: refused — the uniform 404, as for a stranger
    first = client.get(f"{API}/shops/{shop['shop_id']}/approvals", headers=_h(token))
    assert first.status_code == 404 and code(first) == "not-found"
    assert [(r.status_code, code(r)) for r in _shop_requests(client, shop, token)] == [(404, "not-found")] * 3
    # … while the Weespas session is valid: the authority said "active" for each of those requests, and the same
    # token still serves what the person is without the membership
    mine = [c for c in weespas.calls[calls_before:] if c["token"] == token]
    assert len(mine) == 4 and weespas.mode == "active"
    assert client.get(f"{API}/me/saves", headers=_h(token)).status_code == 200
    r = client.get(f"{API}/me/memberships", headers=_h(token))
    assert r.status_code == 200 and r.json() == {"user_uuid": MANAGER, "authorities": []}
    assert client.get(f"{API}/permissions/catalogue", headers=_h(token)).status_code == 200
    # the colleague, untouched, goes on
    assert [r.status_code for r in _shop_requests(client, shop, shop["tokens"][STAFF])] == [200, 200, 200]


def test_ac_c8_5_a_membership_past_its_end_is_refused_on_the_next_request(client, weespas, shop, monkeypatch):
    token = shop["tokens"][STAFF]
    assert [r.status_code for r in _shop_requests(client, shop, token)] == [200, 200, 200]
    # the membership reaches its end date; nothing is written and nobody acts
    later = shop[f"{STAFF}-ends"] + timedelta(seconds=1)
    monkeypatch.setattr(memberships, "utcnow", lambda: later)
    assert [(r.status_code, code(r)) for r in _shop_requests(client, shop, token)] == [(404, "not-found")] * 3
    assert client.get(f"{API}/me/saves", headers=_h(token)).status_code == 200          # the session: still valid
    assert client.get(f"{API}/me/memberships", headers=_h(token)).json()["authorities"] == []
    assert weespas.mode == "active"


def test_ac_c8_5_a_removed_member_cannot_use_an_approval_it_obtained_before(client, weespas, shop, db_session):
    """Authority gathered while a member does not outlive the membership: an approval already granted to the Staff
    member is useless once the membership is revoked — the engine resolves the membership first, on every request."""
    from PE.commerce.core import permissions as perms
    from PE.commerce.core import tenancy
    from PE.commerce.services import authorisation
    grid = perms.validate_grid({"approval_reference": "TEST-ONLY synthetic grid",
                                "grid": {"catalogue.listing.update": {"staff:cashier": "approval_required"}}})
    perms.apply_grid(grid)
    try:
        with tenancy.acting(db_session, tenancy.principal_scope(STAFF)):
            staff = memberships.shop_authority(db_session, STAFF, shop["shop_id"])
            digest = authorisation.operation_digest("POST", "/op", "", b"{}")
            with pytest.raises(authorisation.Refused) as exc:
                authorisation.authorise(db_session, staff, "catalogue.listing.update", operation_ref="POST /op",
                                        digest=digest)
            approval_id = exc.value.approval_id
        r = client.post(f"{API}/shops/{shop['shop_id']}/approvals/{approval_id}/decide",
                        json={"decision": "approve"}, headers=_h(shop["tokens"][MANAGER]))
        assert r.status_code == 200 and r.json()["state"] == "approved"
        r = client.post(f"{API}/businesses/{shop['business_id']}/members/{shop[STAFF]}/revoke", json={},
                        headers=_h(shop["tokens"][OWNER]))
        assert r.status_code == 200
        with tenancy.acting(db_session, tenancy.principal_scope(STAFF)):
            assert memberships.shop_authority(db_session, STAFF, shop["shop_id"]) is None     # no authority at all
        r = client.get(f"{API}/shops/{shop['shop_id']}/approvals/{approval_id}", headers=_h(shop["tokens"][STAFF]))
        assert r.status_code == 404
    finally:
        perms.apply_grid(None)
        db_session.rollback()


# ----------------------------- OD-30 (decided 2026-12-08): deactivated / removed by the Manager -----------------------------

def test_od30_a_staff_member_deactivated_by_its_manager_is_refused_on_the_next_request_while_the_session_stays_valid(
        client, weespas, shop):
    """The Manager of the shop — acting on its own token, within its scope — deactivates the Staff member, whose
    Weespas session stays valid and whose token never changes: the VERY NEXT request is refused (≤ 1 request).
    Reactivated, the same token works again; removed by the Manager, it is refused again, for good."""
    token, manager = shop["tokens"][STAFF], shop["tokens"][MANAGER]
    base = f"{API}/businesses/{shop['business_id']}/members/{shop[STAFF]}"
    assert [r.status_code for r in _shop_requests(client, shop, token)] == [200, 200, 200]
    calls_before = len(weespas.calls)

    r = client.post(f"{base}/deactivate", json={"reason": "deactivated mid-session"}, headers=_h(manager))
    assert r.status_code == 200 and (r.json()["state"], r.json()["deactivated_by"]) == ("deactivated", MANAGER)

    first = client.get(f"{API}/shops/{shop['shop_id']}/approvals", headers=_h(token))
    assert first.status_code == 404 and code(first) == "not-found"
    assert [(r.status_code, code(r)) for r in _shop_requests(client, shop, token)] == [(404, "not-found")] * 3
    mine = [c for c in weespas.calls[calls_before:] if c["token"] == token]
    assert len(mine) == 4 and weespas.mode == "active"                      # the session authority said "active"
    assert client.get(f"{API}/me/saves", headers=_h(token)).status_code == 200
    r = client.get(f"{API}/me/memberships", headers=_h(token))
    assert r.status_code == 200 and r.json() == {"user_uuid": STAFF, "authorities": []}
    # a deactivated Staff member cannot lift its own deactivation, or anybody's
    r = client.post(f"{base}/reactivate", headers=_h(token))
    assert r.status_code == 404 and code(r) == "not-found"
    # the Manager, untouched, goes on — and lifts it: the same token works again on the next request
    assert [r.status_code for r in _shop_requests(client, shop, manager)] == [200, 200, 200]
    r = client.post(f"{base}/reactivate", headers=_h(manager))
    assert r.status_code == 200 and r.json()["state"] == "active"
    assert [r.status_code for r in _shop_requests(client, shop, token)] == [200, 200, 200]

    r = client.post(f"{base}/revoke", json={"reason": "removed mid-session"}, headers=_h(manager))
    assert r.status_code == 200 and (r.json()["state"], r.json()["revoked_by"]) == ("revoked", MANAGER)
    first = client.get(f"{API}/shops/{shop['shop_id']}/permissions/mine", headers=_h(token))
    assert first.status_code == 404 and code(first) == "not-found"
    r = client.post(f"{base}/reactivate", headers=_h(manager))
    assert r.status_code == 409 and code(r) == "membership-not-active"       # a removal is final
    assert weespas.mode == "active"


def test_od30_a_removed_manager_manages_no_staff_on_the_next_request(client, weespas, shop):
    """The Owner removes the Manager mid-session: the Manager's very next staff-management request is refused, and
    the Staff member it would have reached is untouched."""
    manager = shop["tokens"][MANAGER]
    base = f"{API}/businesses/{shop['business_id']}"
    assert client.get(f"{base}/members", headers=_h(manager)).status_code == 200
    r = client.post(f"{base}/members/{shop[MANAGER]}/revoke", json={"reason": "removed"}, headers=_h(shop["tokens"][OWNER]))
    assert r.status_code == 200
    attempts = [
        client.post(f"{base}/members/{shop[STAFF]}/deactivate", json={}, headers=_h(manager)),
        client.post(f"{base}/members/{shop[STAFF]}/revoke", json={}, headers=_h(manager)),
        client.post(f"{base}/invitations", headers=_h(manager),
                    json={"invitee_user_uuid": "rev-late", "role": "staff", "duty_profile": "cashier",
                          "shop_id": shop["shop_id"]}),
        client.get(f"{base}/members", headers=_h(manager)),
    ]
    assert [(r.status_code, code(r)) for r in attempts] == [(404, "not-found")] * 4
    assert [r.status_code for r in _shop_requests(client, shop, shop["tokens"][STAFF])] == [200, 200, 200]
    assert weespas.mode == "active"
