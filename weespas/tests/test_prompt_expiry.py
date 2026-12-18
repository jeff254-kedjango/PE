"""AC-C12-1 — an unopened prompt disappears at 10 s (± 0.5 s) and its body is then stored NOWHERE; an opened one
persists as a conversation. (M12 / WP-C12 §7.2.)

Measured against the REAL Redis commands and scripts (tests/shopfloor_support.py), on the wall clock: nothing here
shortens or mocks the 10 seconds. The sweep after expiry reads every Redis key and value, every row of every table of
the database and everything the application logged, for a canary string that appears only in the prompt bodies.

Component level: Commerce and the bearer are doubles (the cross-service journey repeats the two cases end to end).
"""
from __future__ import annotations

import time

from PE.weespas.shopfloor import config as cfg
from PE.weespas.shopfloor import models as m
from PE.weespas.shopfloor import store

from tests.shopfloor_support import API, every_row_text, every_sf_key, world  # noqa: F401

CANARY = "ZX-CANARY-7f3a91-do-not-store"
N = 24                                   # prompts measured in one run ("measured over many prompts")
TOLERANCE_MS = 500


def _evidence(name: str, doc: dict) -> None:
    """Write a measurement beside the run's log when the runner names an evidence directory."""
    import json
    import os
    target = os.environ.get("SHOPFLOOR_EVIDENCE_DIR")
    if target:
        with open(os.path.join(target, name), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1)


def _floor(world, n: int):
    """n shops, one member each, one customer present in all of them (so that the per-pair limit of one prompt per
    minute does not stand in the way of measuring many prompts at once)."""
    customer = world.user("Customer")
    members = []
    for i in range(n):
        shop = world.commerce.shop(f"shop-{i}", f"Duka {i}")
        member = world.user(f"Member {i}")
        world.commerce.member(shop, member)
        world.enter(customer, shop)
        members.append((shop, member, world.ref_of(member, shop)))
    return customer, members


def test_ac_c12_1_an_unopened_prompt_expires_at_10s_and_its_body_is_stored_nowhere(world, monkeypatch, caplog):
    assert cfg.PROMPT_TTL_MS == 10_000
    monkeypatch.setenv("SHOPFLOOR_LIMIT_PROMPT_CUSTOMER", f"{N * 2}/60")     # the measurement needs N on one screen
    customer, members = _floor(world, N)
    sent = {}
    for i, (shop, member, ref) in enumerate(members):
        t0 = time.monotonic()
        r = world.prompt(member, shop, ref, f"{CANARY}-{i} Karibu! Ask me anything 😊")
        assert r.status_code == 201, r.text
        sent[r.json()["id"]] = (t0, time.monotonic())                        # the body was written between the two
        assert CANARY not in r.text                                          # the sender's answer carries no body
    # while pending: the customer is shown each one, with its body and the milliseconds it has left
    shown = world.sync(customer)["prompts"]
    assert {p["id"] for p in shown} == set(sent) and all(CANARY in p["body"] for p in shown)
    assert all(0 < p["remaining_ms"] <= 10_000 for p in shown)
    assert shown[0]["sender"]["name"].startswith("Member") and shown[0]["shop"]["name"].startswith("Duka")
    # the body is in exactly one place: its own Redis key
    holding = {k for k, v in every_sf_key(world.redis).items() if CANARY in str(v)}
    assert holding == {f"sf:prompt:{pid}" for pid in sent}
    assert CANARY not in every_row_text(world.db)                             # never in the database, even now

    # poll the customer's screen (the same call the browser makes) until the last prompt is gone, timing each one
    gone_at: dict[str, float] = {}
    deadline = time.monotonic() + 13
    while len(gone_at) < N and time.monotonic() < deadline:
        before = time.monotonic()
        visible = {p["id"] for p in world.sync(customer)["prompts"]}
        after = time.monotonic()
        for pid in sent:
            if pid not in visible and pid not in gone_at:
                gone_at[pid] = (before, after)
        time.sleep(0.02)
    assert len(gone_at) == N, "a prompt was still on the customer's screen after 13 s"
    lifetimes = []
    for pid, (t_before_put, t_after_put) in sent.items():
        first_absent_started, first_absent_done = gone_at[pid]
        # the true lifetime lies between these two bounds; both must be inside 10 s ± 0.5 s
        low = (first_absent_started - t_after_put) * 1000
        high = (first_absent_done - t_before_put) * 1000
        lifetimes.append((low, high))
        assert high >= 10_000 - TOLERANCE_MS, f"prompt {pid} vanished early: ≤ {high:.0f} ms"
        assert low <= 10_000 + TOLERANCE_MS, f"prompt {pid} outlived its expiry: ≥ {low:.0f} ms"
    _evidence("ac-c12-1-prompt-expiry-measurement.json", {
        "prompts": N, "ttl_ms": cfg.PROMPT_TTL_MS, "tolerance_ms": TOLERANCE_MS,
        "earliest_possible_disappearance_ms": round(min(l for l, _ in lifetimes), 1),
        "latest_possible_disappearance_ms": round(max(h for _, h in lifetimes), 1),
        "per_prompt_bounds_ms": [[round(l, 1), round(h, 1)] for l, h in lifetimes],
        "method": "each prompt's true lifetime lies between (first poll that no longer shows it started - send "
                  "returned) and (that poll finished - send started); both bounds must be within 10000 +/- 500 ms"})
    print(f"\nAC-C12-1 measured over {N} prompts: disappearance between "
          f"{min(l for l, _ in lifetimes):.0f} and {max(h for _, h in lifetimes):.0f} ms after sending "
          f"(tolerance 10000 ± {TOLERANCE_MS})")

    # ---- the sweep: the body is nowhere ----
    assert not [k for k, v in every_sf_key(world.redis).items() if CANARY in str(k) + str(v)]
    assert not [k for k in every_sf_key(world.redis) if k.startswith("sf:prompt:")]
    assert CANARY not in every_row_text(world.db)
    assert CANARY not in caplog.text                                          # nothing logged it, at DEBUG
    for pid in sent:                                                          # not recoverable through the API
        assert world.client.post(f"{API}/prompts/{pid}/open", headers=world.h(customer)).status_code == 410
        assert store.prompt_peek(pid) == (None, 0) and store.prompt_take(pid) is None
    # what remains is the audit record WITHOUT content (OD-35 interim)
    rows = world.db.query(m.Prompt).all()
    assert len(rows) == N and {r.state for r in rows} == {m.PROMPT_EXPIRED}
    assert "body" not in m.Prompt.__table__.columns and not any(
        c.name in ("body", "text", "content", "message") for c in m.Prompt.__table__.columns)
    # no conversation, no message, no notification came of an unopened prompt
    assert world.db.query(m.Conversation).count() == 0 and world.db.query(m.Message).count() == 0
    from PE.weespas.models.notification import Notification
    assert world.db.query(Notification).count() == 0
    # the member sees what became of the prompt — not its text
    shop, member, _ = members[0]
    mine = world.client.get(f"{API}/shops/{shop}/sync", headers=world.h(member)).json()["prompts"]
    assert mine[0]["state"] == "expired" and "body" not in mine[0] and CANARY not in str(mine)


def test_ac_c12_1_an_opened_prompt_becomes_a_persistent_conversation_that_outlives_the_10_seconds(world, caplog):
    customer, ((shop, member, ref),) = _floor(world, 1)
    r = world.prompt(member, shop, ref, f"{CANARY} We have new stock today 🎉")
    pid = r.json()["id"]
    opened = world.client.post(f"{API}/prompts/{pid}/open", headers=world.h(customer))
    assert opened.status_code == 200 and opened.json()["state"] == "opened"
    cid = opened.json()["conversation_id"]
    # the body left the 10-second store at once (it exists only as the conversation's first message now)
    assert world.redis.get(f"sf:prompt:{pid}") is None
    first = world.read(customer, cid)
    assert len(first) == 1 and first[0]["body"] == f"{CANARY} We have new stock today 🎉"
    assert first[0]["from"] == "shop" and first[0]["sender"]["name"] == "Member 0"
    assert first[0]["sender"]["role_title"] == "Customer assistant" and first[0]["sender"]["shop_name"] == "Duka 0"
    assert world.sync(customer)["prompts"] == []                   # no longer a prompt
    # opening twice is the same conversation
    assert world.client.post(f"{API}/prompts/{pid}/open", headers=world.h(customer)).json()["conversation_id"] == cid
    assert world.say(customer, cid, "Oh nice, what came in?").status_code == 201
    time.sleep(10.6)                                               # past the prompt's expiry
    # the 10-second rule did not touch the opened conversation
    assert [x["body"] for x in world.read(customer, cid)] == [f"{CANARY} We have new stock today 🎉",
                                                              "Oh nice, what came in?"]
    assert world.db.get(m.Prompt, pid).state == m.PROMPT_OPENED
    convs = world.client.get(f"{API}/me/conversations", headers=world.h(customer)).json()["conversations"]
    assert [c["id"] for c in convs] == [cid] and convs[0]["state"] == "open"
    # the member can carry on in it
    assert world.say(member, cid, "Vitenge from Kigali", shop).status_code == 201
    # the log never carried the body, opened or not
    assert CANARY not in caplog.text


def test_no_offline_queue_a_prompt_reaches_only_a_customer_who_is_in_the_shop_now(world):
    customer, ((shop, member, ref),) = _floor(world, 1)
    world.client.delete(f"{API}/shops/{shop}/presence/me", headers=world.h(customer))      # the customer left
    r = world.prompt(member, shop, ref, f"{CANARY} are you still there?")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "customer-not-present"
    assert world.db.query(m.Prompt).count() == 0                   # nothing queued, nothing recorded
    assert not [k for k, v in every_sf_key(world.redis).items() if CANARY in str(v)]
    world.enter(customer, shop)                                    # coming back does not deliver anything late
    assert world.sync(customer)["prompts"] == []
    assert world.prompt(member, shop, "0" * 32, "hello").json()["detail"]["code"] == "customer-not-present"


def test_a_dismissed_prompt_is_deleted_at_once_and_a_persisting_redis_is_refused(world, monkeypatch):
    customer, ((shop, member, ref),) = _floor(world, 1)
    pid = world.prompt(member, shop, ref, f"{CANARY} hi").json()["id"]
    assert world.client.post(f"{API}/prompts/{pid}/dismiss", headers=world.h(customer)).json()["state"] == "dismissed"
    assert world.redis.get(f"sf:prompt:{pid}") is None
    assert world.client.post(f"{API}/prompts/{pid}/open", headers=world.h(customer)).status_code == 410
    # a prompt store that could write the body to disk: the prompt is REFUSED, not sent
    monkeypatch.setenv("SHOPFLOOR_REQUIRE_VOLATILE_REDIS", "1")
    monkeypatch.setenv("SHOPFLOOR_LIMIT_PROMPT_PAIR", "50/60")
    monkeypatch.setattr(store, "volatile_findings", lambda: ["RDB snapshots are enabled (save '3600 1')"])
    r = world.prompt(member, shop, ref, f"{CANARY} again")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "prompts-unavailable"
    assert not [k for k, v in every_sf_key(world.redis).items() if CANARY in str(v)]


def test_the_test_redis_is_volatile(world):
    """The disposable Redis of this run holds prompt bodies in memory only (what production must be checked for)."""
    assert store.volatile_findings() == []
