"""AC-C12-2 — a member of shop A cannot see shop B's presence entries, customer details or conversations (0 over the
route inventory); a member without the presence / conversation permission sees none of shop A's. API level here
(tests/shopfloor_support.py: Commerce is a double that answers exactly as Commerce does — 404 for a non-member, 403
for a member without the permission); the DATABASE level is tests/postgres/test_shop_floor_row_security.py.
"""
from __future__ import annotations

import re

import pytest

from PE.weespas.main import app
from PE.weespas.shopfloor import authority, store

from tests.route_inventory import api_routes
from tests.shopfloor_support import API, WEBM, png, world  # noqa: F401

SECRET = "PRIVATE-TO-SHOP-A-9c41"


@pytest.fixture
def two_shops(world):
    a, b = world.commerce.shop("shop-a", "Duka A"), world.commerce.shop("shop-b", "Duka B")
    member_a, member_b = world.user("Member A"), world.user("Member B")
    world.commerce.member(a, member_a)
    world.commerce.member(b, member_b)
    customer = world.user("Njoki Private", visibility="named", share_phone=True, avatar="/uploads/avatars/n.webp")
    cid = world.conversation(customer, a)
    world.say(customer, cid, f"{SECRET} my budget is small")
    world.say(member_a, cid, f"{SECRET} noted", a)
    img = world.upload(customer, cid, png(), kind="image", content_type="image/png").json()
    call = world.client.post(f"{API}/me/conversations/{cid}/calls", headers=world.h(customer)).json()
    return {"a": a, "b": b, "member_a": member_a, "member_b": member_b, "customer": customer, "cid": cid,
            "attachment": img["attachment"]["id"], "message": img["id"], "call": call["id"]}


def _member_routes():
    """Every shop-scoped member route of the shop floor, from the application's own route table."""
    out = []
    for methods, path, _dep in api_routes(app):
        if path.startswith(f"{API}/shops/{{shop_id}}/") and not path.endswith(("/presence/heartbeat", "/presence/me",
                                                                             "/conversation")):
            for method in methods:
                out.append((method, path))
    return sorted(out)


def _fill(path: str, w: dict, shop: str) -> str:
    values = {"shop_id": shop, "conversation_id": w["cid"], "attachment_id": w["attachment"],
              "message_id": w["message"], "call_id": w["call"]}
    return re.sub(r"{(\w+)}", lambda mo: values[mo.group(1)], path)


def _body(path: str) -> dict:
    if path.endswith("/messages"):
        return {"json": {"kind": "text", "body": "let me in"}}
    if path.endswith("/prompts"):
        return {"json": {"presence_ref": "0" * 32, "body": "hello"}}
    if path.endswith("/read"):
        return {"json": {"seq": 1}}
    if path.endswith("/report"):
        return {"json": {"reason": "spam"}}
    if path.endswith("/signal"):
        return {"json": {"type": "offer", "payload": {"sdp": "x"}}}
    if path.endswith("/attachments"):
        return {"files": {"file": ("a.png", png(), "image/png")}, "data": {"kind": "image"}}
    return {}


def test_ac_c12_2_another_shops_member_gets_nothing_over_the_whole_route_inventory(world, two_shops):
    w = two_shops
    routes = _member_routes()
    assert len(routes) >= 22, routes                      # the inventory is the application's, not a list typed here
    leaks = []
    for intruder, label in ((w["member_b"], "member of shop B"), (world.user("Stranger"), "no membership at all")):
        for method, path in routes:
            url = _fill(path, w, w["a"])                  # shop A's resources, addressed directly
            r = world.client.request(method, url, headers=world.h(intruder), **(_body(path) if method != "GET" else {}))
            if r.status_code != 404 or SECRET in r.text or "Njoki" in r.text or str(w["customer"].phone) in r.text:
                leaks.append(f"{label}: {method} {path} → {r.status_code} {r.text[:120]}")
    assert leaks == []
    # … and shop B's member, in their OWN shop, sees none of shop A's presence, conversations or calls
    world.enter(w["customer"], w["a"])
    own = world.client.get(f"{API}/shops/{w['b']}/sync", headers=world.h(w["member_b"])).json()
    assert own["presence"] == [] and own["conversations"] == [] and own["calls"] == [] and own["prompts"] == []
    # shop A's conversation addressed THROUGH shop B's path: not found either
    for tail in ("/messages", "/customer", f"/attachments/{w['attachment']}"):
        r = world.client.get(f"{API}/shops/{w['b']}/conversations/{w['cid']}{tail}", headers=world.h(w["member_b"]))
        assert r.status_code == 404, tail
    assert world.client.post(f"{API}/shops/{w['b']}/calls/{w['call']}/accept",
                             headers=world.h(w["member_b"])).status_code == 404
    # nothing was written by any of it
    assert [x["body"] for x in world.read(w["customer"], w["cid"]) if x["kind"] == "text"] == [
        f"{SECRET} my budget is small", f"{SECRET} noted"]


def test_ac_c12_2_a_member_without_the_permission_sees_none_of_it(world, two_shops):
    w = two_shops
    world.enter(w["customer"], w["a"])
    # a member of shop A with NO shop-floor permission (the safe minimum of an empty duty profile)
    bare = world.user("Bare Staff")
    world.commerce.members[(w["a"], str(bare.id))] = {"role": "staff", "role_title": "Cashier", "caps": set()}
    for method, path in _member_routes():
        r = world.client.request(method, _fill(path, w, w["a"]), headers=world.h(bare),
                                 **(_body(path) if method != "GET" else {}))
        assert r.status_code == 403, f"{method} {path} → {r.status_code} {r.text[:100]}"
        assert SECRET not in r.text and "Njoki" not in r.text
    # presence only: sees who is on the floor, pseudonymously — and no conversation, no profile, no name
    only_presence = world.user("Door Greeter")
    world.commerce.member(w["a"], only_presence, "presence")
    doc = world.client.get(f"{API}/shops/{w['a']}/sync", headers=world.h(only_presence)).json()
    assert doc["capabilities"] == {"presence": True, "conversations": False, "profile": False}
    assert len(doc["presence"]) == 1 and doc["presence"][0]["label"].startswith("Visitor ")
    assert doc["presence"][0]["named"] is False and doc["presence"][0]["conversation_id"] is None
    assert doc["conversations"] == [] and "Njoki" not in str(doc)
    assert world.client.get(f"{API}/shops/{w['a']}/conversations/{w['cid']}/messages",
                            headers=world.h(only_presence)).status_code == 403
    assert world.prompt(only_presence, w["a"], doc["presence"][0]["presence_ref"], "hi").status_code == 403
    # conversations only: reads them, cannot reply, cannot see the floor, cannot read the profile
    reader = world.user("Reader")
    world.commerce.member(w["a"], reader, "conversations")
    doc = world.client.get(f"{API}/shops/{w['a']}/sync", headers=world.h(reader)).json()
    assert doc["presence"] == [] and len(doc["conversations"]) == 1
    assert doc["conversations"][0]["customer"]["named"] is False and "Njoki" not in str(doc)
    assert world.say(reader, w["cid"], "may I?", w["a"]).status_code == 403
    assert world.client.get(f"{API}/shops/{w['a']}/conversations/{w['cid']}/customer",
                            headers=world.h(reader)).status_code == 403
    assert world.client.post(f"{API}/shops/{w['a']}/calls/{w['call']}/accept", headers=world.h(reader)).status_code == 403


def test_customer_details_reach_a_member_only_by_the_customers_choice_and_the_members_permission(world):
    a = world.commerce.shop("shop-a", "Duka A")
    member = world.user("Member A")
    world.commerce.member(a, member)
    quiet = world.user("Quiet Customer")                                   # the interim default: pseudonymous
    cid = world.conversation(quiet, a)
    entry = world.presence(member, a)[0]
    assert entry["label"].startswith("Visitor ") and entry["named"] is False and entry["avatar"] is None
    profile = world.client.get(f"{API}/shops/{a}/conversations/{cid}/customer", headers=world.h(member)).json()
    assert profile["phone"] is None and profile["phone_shared"] is False and "Quiet" not in str(profile)
    doc = world.client.get(f"{API}/shops/{a}/sync", headers=world.h(member)).json()
    assert quiet.name not in str(doc) and quiet.phone not in str(doc) and str(quiet.id) not in str(doc)
    assert quiet.email not in str(doc)
    # the customer chooses to be named — still no phone number
    r = world.client.put(f"{API}/me/settings", json={"presence_visibility": "named"}, headers=world.h(quiet))
    assert r.json()["share_phone_with_shops"] is False
    world.enter(quiet, a)
    assert world.presence(member, a)[0]["label"] == "Quiet Customer"
    profile = world.client.get(f"{API}/shops/{a}/conversations/{cid}/customer", headers=world.h(member)).json()
    assert profile["label"] == "Quiet Customer" and profile["phone"] is None
    # … and only the explicit setting releases the phone number, to a member holding customers.profile.read
    world.client.put(f"{API}/me/settings", json={"share_phone_with_shops": True}, headers=world.h(quiet))
    profile = world.client.get(f"{API}/shops/{a}/conversations/{cid}/customer", headers=world.h(member)).json()
    assert profile["phone"] == quiet.phone and profile["phone_shared"] is True
    # the pseudonym is per shop: another shop cannot correlate the same person
    assert store.pseudonym("shop-a", str(quiet.id)) != store.pseudonym("shop-b", str(quiet.id))


def test_presence_exists_only_in_an_active_shop_context_and_lapses(world, monkeypatch):
    a = world.commerce.shop("shop-a", "Duka A")
    member, customer = world.user("Member A"), world.user("Walker")
    world.commerce.member(a, member)
    assert world.presence(member, a) == []                                  # browsing elsewhere: not there
    assert world.enter(customer, a)["visible_to_shop"] is True
    assert len(world.presence(member, a)) == 1
    # leaving ends it at once
    world.client.delete(f"{API}/shops/{a}/presence/me", headers=world.h(customer))
    assert world.presence(member, a) == []
    # … and so does simply not heart-beating any more (the page was closed): the entry expires by itself
    monkeypatch.setenv("SHOPFLOOR_PRESENCE_TTL_S", "5")
    world.enter(customer, a)
    assert len(world.presence(member, a)) == 1
    import time
    time.sleep(5.3)
    assert world.presence(member, a) == []
    assert not [k for k in world.redis.scan_iter("sf:presence:e:*")]         # no trace: there is no presence history
    # hidden: never on any floor; and switching to hidden removes a live entry immediately
    monkeypatch.setenv("SHOPFLOOR_PRESENCE_TTL_S", "45")
    world.enter(customer, a)
    world.client.put(f"{API}/me/settings", json={"presence_visibility": "hidden"}, headers=world.h(customer))
    assert world.presence(member, a) == []
    assert world.enter(customer, a)["visible_to_shop"] is False and world.presence(member, a) == []
    # a shop that does not exist (or is not discoverable) has no floor
    assert world.client.post(f"{API}/shops/ghost/presence/heartbeat", headers=world.h(customer)).status_code == 404


def test_commerce_unavailable_means_not_authorised(world, two_shops):
    w = two_shops
    world.commerce.down = True
    r = world.client.get(f"{API}/shops/{w['a']}/sync", headers=world.h(w["member_a"]))
    assert r.status_code == 503 and SECRET not in r.text
    assert world.say(w["member_a"], w["cid"], "hello?", w["a"]).status_code == 503
    world.commerce.down = False
    # a membership that ended a moment ago: the very next request is refused (reads are not cached in this suite)
    world.commerce.remove(w["a"], w["member_a"])
    assert world.client.get(f"{API}/shops/{w['a']}/sync", headers=world.h(w["member_a"])).status_code == 404
    assert world.say(w["member_a"], w["cid"], "still me", w["a"]).status_code == 404


def test_every_member_action_is_asked_of_commerce_and_reads_may_be_cached_briefly(world, monkeypatch):
    a = world.commerce.shop("shop-a", "Duka A")
    member, customer = world.user("Member A"), world.user("C")
    world.commerce.member(a, member)
    cid = world.conversation(customer, a)
    world.commerce.calls.clear()
    for i in range(3):
        assert world.say(member, cid, f"reply {i}", a).status_code == 201
    asked = [c for c in world.commerce.calls if c[2] == "reply"]
    assert len(asked) == 3 and all(c[1] == "POST" for c in asked)          # one fresh, attributed decision per reply
    # with the read cache on (the default, 3 s) a polling console asks Commerce once, not once per poll
    monkeypatch.setenv("SHOPFLOOR_AUTHORITY_CACHE_S", "3")
    authority.clear_cache()
    world.commerce.calls.clear()
    for _ in range(5):
        world.client.get(f"{API}/shops/{a}/sync", headers=world.h(member))
    reads = [c for c in world.commerce.calls if c[2] == "conversations"]
    assert len(reads) == 1
    # … while an action is still asked every time
    world.commerce.calls.clear()
    world.say(member, cid, "a", a), world.say(member, cid, "b", a)
    assert len([c for c in world.commerce.calls if c[2] == "reply"]) == 2
