"""AC-C12-3 — block, mute, report and end take effect within one message; a blocked shop cannot send a prompt.
(M12 / WP-C12 §7.3, §7.7.) Component tests (tests/shopfloor_support.py)."""
from __future__ import annotations

from PE.weespas.shopfloor import models as m

from tests.shopfloor_support import API, every_sf_key, world  # noqa: F401


def _setup(world, monkeypatch=None):
    shop = world.commerce.shop("shop-a", "Duka A")
    member, customer = world.user("Member A"), world.user("Customer")
    world.commerce.member(shop, member)
    cid = world.conversation(customer, shop)
    assert world.say(customer, cid, "hello").status_code == 201
    assert world.say(member, cid, "karibu", shop).status_code == 201
    return shop, member, customer, cid


def test_ac_c12_3_block_takes_effect_within_one_message_and_a_blocked_shop_cannot_prompt(world, monkeypatch):
    monkeypatch.setenv("SHOPFLOOR_LIMIT_PROMPT_PAIR", "50/60")
    shop, member, customer, cid = _setup(world)
    ref = world.ref_of(member, shop)
    pending = world.prompt(member, shop, ref, "SPECIAL-OFFER-still-pending").json()["id"]
    r = world.client.post(f"{API}/me/conversations/{cid}/block", headers=world.h(customer))
    assert r.status_code == 200 and r.json()["blocked"] is True and r.json()["state"] == "ended"
    # the VERY NEXT message of the shop is refused …
    nxt = world.say(member, cid, "please come back", shop)
    assert nxt.status_code == 403 and nxt.json()["detail"]["code"] == "blocked"
    # … the pending prompt is gone (its body deleted), the customer is off the shop's floor, and no new prompt goes out
    assert world.sync(customer)["prompts"] == []
    assert not [k for k, v in every_sf_key(world.redis).items() if "SPECIAL-OFFER" in str(v)]
    assert world.client.post(f"{API}/prompts/{pending}/open", headers=world.h(customer)).status_code == 410
    assert world.presence(member, shop) == []
    world.enter(customer, shop)                                        # even while the customer browses the shop again
    assert world.presence(member, shop) == []
    blocked = world.prompt(member, shop, ref, "one more offer")
    assert blocked.status_code in (403, 409) and blocked.json()["detail"]["code"] in (
        "customer-not-accepting-prompts", "customer-not-present")
    assert world.db.query(m.Prompt).filter(m.Prompt.state == m.PROMPT_PENDING).count() == 0
    # nothing reached the customer after the block
    assert [x["body"] for x in world.read(customer, cid)] == ["hello", "karibu"]
    # a call cannot be started across a block, and the customer cannot write into it either
    assert world.client.post(f"{API}/me/conversations/{cid}/calls", headers=world.h(customer)).status_code == 403
    assert world.say(customer, cid, "…").json()["detail"]["code"] == "blocked"
    # the customer's own list of blocked shops, and undoing it
    assert world.client.get(f"{API}/me/blocks", headers=world.h(customer)).json()["blocks"][0]["shop_id"] == shop
    assert world.client.delete(f"{API}/me/blocks/{shop}", headers=world.h(customer)).status_code == 204
    assert world.say(customer, cid, "ok, I am back").status_code == 201


def test_ac_c12_3_a_prompt_to_a_customer_who_blocked_the_shop_is_refused_even_if_present_in_redis(world, monkeypatch):
    """The block is checked on its own — not only through "the customer is not on the floor"."""
    monkeypatch.setenv("SHOPFLOOR_LIMIT_PROMPT_PAIR", "50/60")
    shop, member, customer, cid = _setup(world)
    ref = world.ref_of(member, shop)
    world.client.post(f"{API}/me/conversations/{cid}/block", headers=world.h(customer))
    from PE.weespas.shopfloor import store
    store.presence_touch(shop, str(customer.id), {"v": "pseudonymous"})        # force a presence entry
    r = world.prompt(member, shop, ref, "you cannot hide")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "customer-not-accepting-prompts"
    assert world.sync(customer)["prompts"] == []


def test_ac_c12_3_mute_silences_the_shop_within_one_message(world, monkeypatch):
    monkeypatch.setenv("SHOPFLOOR_LIMIT_PROMPT_PAIR", "50/60")
    shop, member, customer, cid = _setup(world)
    world.client.post(f"{API}/me/conversations/{cid}/read", json={"seq": 2}, headers=world.h(customer))
    from PE.weespas.models.notification import Notification
    before = world.db.query(Notification).filter(Notification.user_id == customer.id).count()
    r = world.client.post(f"{API}/me/conversations/{cid}/mute", headers=world.h(customer))
    assert r.json()["muted"] is True
    # the next prompt is refused; the next message is stored (the conversation stays usable) but raises no notice
    ref = world.ref_of(member, shop)
    p = world.prompt(member, shop, ref, "psst")
    assert p.status_code == 403 and p.json()["detail"]["code"] == "customer-not-accepting-prompts"
    assert world.say(member, cid, "quiet message", shop).status_code == 201
    assert world.db.query(Notification).filter(Notification.user_id == customer.id).count() == before
    conv = world.sync(customer)["conversations"][0]
    assert conv["muted"] is True and conv["unread"] == 1
    # a member cannot mute on the customer's behalf; unmuting restores prompts
    assert world.client.post(f"{API}/shops/{shop}/conversations/{cid}/mute", headers=world.h(member)).status_code in (404, 405)
    world.client.post(f"{API}/me/conversations/{cid}/unmute", headers=world.h(customer))
    world.client.post(f"{API}/me/conversations/{cid}/end", headers=world.h(customer))
    assert world.prompt(member, shop, ref, "welcome back").status_code == 201


def test_ac_c12_3_end_stops_the_shop_within_one_message(world):
    shop, member, customer, cid = _setup(world)
    call = world.client.post(f"{API}/me/conversations/{cid}/calls", headers=world.h(customer)).json()
    r = world.client.post(f"{API}/me/conversations/{cid}/end", headers=world.h(customer))
    assert r.json()["state"] == "ended"
    nxt = world.say(member, cid, "one last thing", shop)
    assert nxt.status_code == 409 and nxt.json()["detail"]["code"] == "conversation-ended"
    assert world.db.get(m.Call, call["id"]).state == m.CALL_ENDED          # the ringing call ended with it
    assert world.client.post(f"{API}/shops/{shop}/calls/{call['id']}/accept",
                             headers=world.h(member)).status_code == 409
    # the member may end it too
    world.say(customer, cid, "reopened")
    r = world.client.post(f"{API}/shops/{shop}/conversations/{cid}/end", headers=world.h(member))
    assert r.json()["state"] == "ended" and r.json()["ended_by"] == "shop"


def test_ac_c12_3_report_is_recorded_at_once_and_can_block_in_the_same_request(world):
    shop, member, customer, cid = _setup(world)
    r = world.client.post(f"{API}/me/conversations/{cid}/report", headers=world.h(customer),
                          json={"reason": "harassment", "note": "kept insisting", "also_block": True})
    assert r.status_code == 201 and r.json()["conversation"]["blocked"] is True
    row = world.db.query(m.Report).one()
    assert (row.reason, row.reporter_side, row.shop_id, row.state) == ("harassment", "customer", shop, "open")
    assert world.say(member, cid, "sorry", shop).json()["detail"]["code"] == "blocked"       # within one message
    assert world.client.post(f"{API}/me/conversations/{cid}/report", headers=world.h(customer),
                             json={"reason": "because"}).status_code == 422


def test_a_prompt_can_be_reported_and_blocked_without_opening_it(world, monkeypatch):
    monkeypatch.setenv("SHOPFLOOR_LIMIT_PROMPT_PAIR", "50/60")
    shop = world.commerce.shop("shop-a", "Duka A")
    member, customer = world.user("Member A"), world.user("Customer")
    world.commerce.member(shop, member)
    world.enter(customer, shop)
    ref = world.ref_of(member, shop)
    pid = world.prompt(member, shop, ref, "UNWANTED-PROMPT-TEXT").json()["id"]
    r = world.client.post(f"{API}/prompts/{pid}/report", json={"reason": "spam"}, headers=world.h(customer))
    assert r.status_code == 200 and r.json()["blocked"] is True
    assert not [k for k, v in every_sf_key(world.redis).items() if "UNWANTED" in str(v)]       # the body is gone
    report = world.db.query(m.Report).one()
    assert report.prompt_id == pid and "UNWANTED" not in str(report.note)                      # … and was not kept
    assert world.prompt(member, shop, ref, "again").status_code in (403, 409)
    assert world.db.query(m.Conversation).count() == 0


def test_a_shop_can_block_and_report_an_abusive_customer_with_the_reply_permission(world):
    shop, member, customer, cid = _setup(world)
    reader = world.user("Reader")
    world.commerce.member(shop, reader, "conversations")
    assert world.client.post(f"{API}/shops/{shop}/conversations/{cid}/block", headers=world.h(reader)).status_code == 403
    r = world.client.post(f"{API}/shops/{shop}/conversations/{cid}/block", headers=world.h(member))
    assert r.json()["blocked_by_shop"] is True
    assert world.say(customer, cid, "!!!").json()["detail"]["code"] == "blocked"               # within one message
    assert world.client.post(f"{API}/me/conversations/{cid}/calls", headers=world.h(customer)).status_code == 403
    world.enter(customer, shop)
    assert world.presence(member, shop) == []
    assert world.client.post(f"{API}/shops/{shop}/conversations/{cid}/unblock", headers=world.h(member)).status_code == 200
    assert world.say(customer, cid, "sorry").status_code == 201
