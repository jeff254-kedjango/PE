"""AC-C12-7 — the prompt and message limits hold under a scripted flood: 0 deliveries above the limit.
(M12 / WP-C12 §7.7.) The limits are the ENGINEERING DEFAULTS of shopfloor/config.py — NEEDS OWNER DECISION; the
tests read the figure in force, so an approved figure changes nothing here. The counters are the real Redis script.

The same module records the baseline the defaults were judged against: how fast the unthrottled path is.
Component tests (tests/shopfloor_support.py); the concurrent flood on PostgreSQL is in
tests/postgres/test_shop_floor_row_security.py.
"""
from __future__ import annotations

import threading
import time

import pytest

from PE.weespas.shopfloor import config as cfg
from PE.weespas.shopfloor import models as m
from PE.weespas.shopfloor import store

from tests.shopfloor_support import API, png, world  # noqa: F401


def _setup(world):
    shop = world.commerce.shop("shop-a", "Duka A")
    member, customer = world.user("Member A"), world.user("Customer")
    world.commerce.member(shop, member)
    cid = world.conversation(customer, shop)
    return shop, member, customer, cid


def test_the_limits_are_explicit_configurable_and_marked_as_the_owners_decision(world, monkeypatch):
    assert set(cfg.LIMIT_DEFAULTS) == {"prompt_member", "prompt_member_hour", "prompt_pair", "prompt_pair_hour",
                                       "prompt_customer", "message_conversation", "message_user", "attachment_user",
                                       "call_customer", "report_user"}
    assert all(lim.count > 0 and lim.window_s > 0 and what and why for lim, what, why in cfg.LIMIT_DEFAULTS.values())
    assert cfg.limit("message_conversation") == cfg.Limit(20, 60)
    monkeypatch.setenv("SHOPFLOOR_LIMIT_MESSAGE_CONVERSATION", "5/30")
    assert cfg.limit("message_conversation") == cfg.Limit(5, 30)
    monkeypatch.setenv("SHOPFLOOR_LIMIT_MESSAGE_CONVERSATION", "garbage")
    assert cfg.limit("message_conversation") == cfg.Limit(20, 60)                 # a bad value is not "no limit"


def test_ac_c12_7_a_message_flood_delivers_nothing_above_the_limit(world):
    shop, member, customer, cid = _setup(world)
    limit = cfg.limit("message_conversation").count
    flood = limit * 5
    codes = [world.say(member, cid, f"flood {i}", shop).status_code for i in range(flood)]
    assert codes[:limit] == [201] * limit
    assert set(codes[limit:]) == {429} and len(codes[limit:]) == flood - limit
    # DELIVERIES: what the customer can actually read — exactly the limit, not one more
    delivered = world.read(customer, cid, limit=200)
    assert len(delivered) == limit and [x["body"] for x in delivered] == [f"flood {i}" for i in range(limit)]
    assert world.db.query(m.Message).count() == limit
    r = world.say(member, cid, "one more", shop)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "rate-limited"
    assert r.json()["detail"]["limit"] == "message_conversation" and int(r.headers["retry-after"]) >= 1
    # the limit is per person: the customer is not throttled by the member's flood — and has their own
    codes = [world.say(customer, cid, f"c {i}").status_code for i in range(limit + 10)]
    assert codes.count(201) == limit and codes.count(429) == 10
    assert len(world.read(member, cid, shop, limit=200)) == 2 * limit


def test_ac_c12_7_the_per_person_message_limit_holds_across_conversations(world, monkeypatch):
    monkeypatch.setenv("SHOPFLOOR_LIMIT_MESSAGE_CONVERSATION", "1000/60")          # isolate the per-person limit
    customer = world.user("Chatty")
    limit = cfg.limit("message_user").count
    cids = [world.conversation(customer, world.commerce.shop(f"shop-{i}", f"Duka {i}")) for i in range(4)]
    codes = [world.say(customer, cids[i % 4], f"m {i}").status_code for i in range(limit + 25)]
    assert codes.count(201) == limit and codes.count(429) == 25
    assert world.db.query(m.Message).count() == limit


def test_ac_c12_7_a_prompt_flood_delivers_nothing_above_the_limits(world):
    """One member, many customers on the floor: the member limit. One shop, one customer: the pair limit. Many
    shops, one customer: the customer's limit."""
    shop = world.commerce.shop("shop-a", "Duka A")
    member = world.user("Eager Member")
    world.commerce.member(shop, member)
    customers = [world.user(f"C{i}") for i in range(20)]
    refs = {}
    for c in customers:
        world.enter(c, shop)
        refs[c.id] = store.pseudonym(shop, str(c.id))[0]
    member_limit = cfg.limit("prompt_member").count
    codes = [world.prompt(member, shop, refs[c.id], "Karibu!").status_code for c in customers]
    assert codes.count(201) == member_limit and codes.count(429) == len(customers) - member_limit
    shown = sum(len(world.sync(c)["prompts"]) for c in customers)
    assert shown == member_limit                                               # deliveries == the limit
    assert world.db.query(m.Prompt).count() == member_limit
    assert len(list(world.redis.scan_iter("sf:prompt:*"))) == member_limit

    # the pair limit: a second member of the same shop cannot get around "one prompt per customer per minute"
    second = world.user("Second Member")
    world.commerce.member(shop, second)
    target = customers[0]
    assert len(world.sync(target)["prompts"]) == 1
    for _ in range(10):
        r = world.prompt(second, shop, refs[target.id], "me too!")
        assert r.status_code == 429 and r.json()["detail"]["limit"] == "prompt_pair"
    assert len(world.sync(target)["prompts"]) == 1

    # the customer's limit: many shops prompting one customer
    walker = world.user("Walker")
    cust_limit = cfg.limit("prompt_customer").count
    results = []
    for i in range(cust_limit + 6):
        s = world.commerce.shop(f"mall-{i}", f"Mall shop {i}")
        mem = world.user(f"Mall member {i}")
        world.commerce.member(s, mem)
        world.enter(walker, s)
        results.append(world.prompt(mem, s, store.pseudonym(s, str(walker.id))[0], "Welcome!").status_code)
    assert results.count(201) == cust_limit and results.count(429) == 6
    assert len(world.sync(walker)["prompts"]) == cust_limit                    # 0 deliveries above the limit


def test_ac_c12_7_attachment_call_and_report_floods(world, monkeypatch):
    shop, member, customer, cid = _setup(world)
    monkeypatch.setenv("SHOPFLOOR_LIMIT_MESSAGE_CONVERSATION", "1000/60")
    monkeypatch.setenv("SHOPFLOOR_LIMIT_MESSAGE_USER", "1000/60")
    att = cfg.limit("attachment_user").count
    codes = [world.upload(customer, cid, png(), kind="image", content_type="image/png").status_code
             for _ in range(att + 5)]
    assert codes.count(201) == att and codes.count(429) == 5
    assert world.db.query(m.Attachment).count() == att
    assert len([x for x in world.read(member, cid, shop, limit=200) if x["kind"] == "image"]) == att
    # calls: ring, cancel, ring again … the fourth within five minutes is refused
    calls = cfg.limit("call_customer").count
    outcomes = []
    for _ in range(calls + 3):
        r = world.client.post(f"{API}/me/conversations/{cid}/calls", headers=world.h(customer))
        outcomes.append(r.status_code)
        if r.status_code == 201:
            world.client.post(f"{API}/me/calls/{r.json()['id']}/end", headers=world.h(customer))
    assert outcomes.count(201) == calls and outcomes.count(429) == 3
    assert world.db.query(m.Call).count() == calls
    reports = cfg.limit("report_user").count
    codes = [world.client.post(f"{API}/me/conversations/{cid}/report", json={"reason": "spam"},
                               headers=world.h(customer)).status_code for _ in range(reports + 4)]
    assert codes.count(201) == reports and codes.count(429) == 4


def test_ac_c12_7_the_counter_is_atomic_under_concurrency(world):
    """200 concurrent hits on one counter with a limit of 20: exactly 20 admitted (one Lua script per hit)."""
    admitted, refused = [], []
    barrier = threading.Barrier(40)

    def worker():
        barrier.wait()
        for _ in range(5):
            try:
                store.hit("message_conversation", "race")
                admitted.append(1)
            except store.RateLimited:
                refused.append(1)

    threads = [threading.Thread(target=worker) for _ in range(40)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(admitted) == cfg.limit("message_conversation").count == 20 and len(refused) == 180


def test_a_limit_that_cannot_be_counted_admits_nothing(world, monkeypatch):
    shop, member, customer, cid = _setup(world)
    from redis.exceptions import ConnectionError as RedisConnectionError

    def boom(*a, **kw):
        raise RedisConnectionError("redis is down")

    monkeypatch.setattr(world.redis, "eval", boom)
    r = world.say(customer, cid, "does this get through?")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "shop-floor-unavailable"
    assert world.db.query(m.Message).count() == 0                                # fail closed: nothing delivered


def test_baseline_how_fast_is_the_unthrottled_path(world, monkeypatch):
    """BENCHMARK (recorded, not a threshold): messages per second one sender achieves with the limits lifted — the
    behaviour a flood would have without them, and the figure the defaults are judged against."""
    monkeypatch.setenv("SHOPFLOOR_LIMIT_MESSAGE_CONVERSATION", "100000/60")
    monkeypatch.setenv("SHOPFLOOR_LIMIT_MESSAGE_USER", "100000/60")
    shop, member, customer, cid = _setup(world)
    n = 300
    t0 = time.perf_counter()
    for i in range(n):
        assert world.say(customer, cid, f"bench {i}").status_code == 201
    dt = time.perf_counter() - t0
    rate = n / dt
    from tests.test_prompt_expiry import _evidence
    _evidence("ac-c12-7-baseline-unthrottled.json", {
        "messages": n, "seconds": round(dt, 2), "messages_per_second": round(rate, 1),
        "messages_per_minute": round(rate * 60), "default_limit": str(cfg.LIMIT_DEFAULTS["message_conversation"][0]),
        "setting": "in-process TestClient, SQLite, one sender, limits lifted; a shared, loaded development host"})
    print(f"\nBASELINE unthrottled send path (in-process, SQLite, 1 sender): {n} messages in {dt:.2f} s "
          f"= {rate:.0f} msg/s = {rate * 60:.0f} per minute; default limit: {cfg.LIMIT_DEFAULTS['message_conversation'][0]}")
    # recorded, not a performance threshold (the host is shared): only that an unthrottled script would deliver many
    # times what the limit admits — i.e. the limit, not the server's speed, is what bounds a flood
    assert rate * 60 > cfg.LIMIT_DEFAULTS["message_conversation"][0].count * 10
