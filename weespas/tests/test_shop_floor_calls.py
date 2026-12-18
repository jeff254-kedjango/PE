"""AC-C12-6 (second half) — a live call connects customer ↔ authorised member and ends cleanly on either side; no
recording exists. OD-37 interim: only the customer starts a call. (M12 / WP-C12 §7.5.)

What is exercised: the signalling relay and the call lifecycle, with two scripted peers exchanging an offer, an
answer and ICE candidates through the real routes and the real Redis lists. NOT exercised here: audio — there is
none on the server to exercise; the browsers' media path is the cross-service journey's (fake devices).
Component tests (tests/shopfloor_support.py)."""
from __future__ import annotations

import time

from sqlalchemy import inspect

from PE.weespas.main import app
from PE.weespas.shopfloor import config as cfg, models as m

from tests.route_inventory import api_routes
from tests.shopfloor_support import API, every_sf_key, world  # noqa: F401

OFFER = {"type": "offer", "sdp": "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"}
ANSWER = {"type": "answer", "sdp": "v=0\r\no=- 3 4 IN IP4 127.0.0.1\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"}


def _setup(world):
    shop = world.commerce.shop("shop-a", "Duka A")
    member, customer = world.user("Wanjiru"), world.user("Customer")
    world.commerce.member(shop, member, title="Sales assistant")
    cid = world.conversation(customer, shop)
    return shop, member, customer, cid


def _ring(world, customer, cid):
    r = world.client.post(f"{API}/me/conversations/{cid}/calls", headers=world.h(customer))
    assert r.status_code == 201, r.text
    return r.json()


def test_ac_c12_6_a_call_connects_customer_and_authorised_member_and_ends_cleanly_from_the_customer(world):
    shop, member, customer, cid = _setup(world)
    call = _ring(world, customer, cid)
    assert call["state"] == "ringing" and call["initiated_by"] == "customer" and call["recording"] is False
    k = call["id"]
    # the member's console shows it ringing; the member accepts
    ringing = world.client.get(f"{API}/shops/{shop}/sync", headers=world.h(member)).json()["calls"]
    assert [c["id"] for c in ringing] == [k] and ringing[0]["customer_label"].startswith("Visitor ")
    acc = world.client.post(f"{API}/shops/{shop}/calls/{k}/accept", headers=world.h(member))
    assert acc.status_code == 200 and acc.json()["state"] == "accepted"
    assert ("call" in [c[2] for c in world.commerce.calls])                    # Commerce was asked: customers.call.answer
    # the customer learns who answered — name and title in the shop
    live = world.sync(customer)["calls"]
    assert live[0]["state"] == "accepted" and live[0]["answered_by"] == {"name": "Wanjiru", "role_title": "Sales assistant"}
    # signalling: offer → member, answer → customer, candidates both ways; each side reads only what is addressed to it
    cust, memb = f"{API}/me/calls/{k}", f"{API}/shops/{shop}/calls/{k}"
    assert world.client.post(f"{cust}/signal", json={"type": "offer", "payload": OFFER}, headers=world.h(customer)).status_code == 200
    got = world.client.get(f"{memb}/signal", headers=world.h(member)).json()
    assert got["signals"] == [{"type": "offer", "payload": OFFER}] and got["next"] == 1
    world.client.post(f"{memb}/signal", json={"type": "answer", "payload": ANSWER}, headers=world.h(member))
    world.client.post(f"{memb}/signal", json={"type": "candidate", "payload": {"candidate": "candidate:1 1 udp 1 127.0.0.1 5000 typ host"}}, headers=world.h(member))
    world.client.post(f"{cust}/signal", json={"type": "candidate", "payload": {"candidate": "candidate:2 1 udp 1 127.0.0.1 5001 typ host"}}, headers=world.h(customer))
    got = world.client.get(f"{cust}/signal", headers=world.h(customer)).json()
    assert [s["type"] for s in got["signals"]] == ["answer", "candidate"] and got["signals"][0]["payload"] == ANSWER
    assert world.client.get(f"{cust}/signal", params={"after": got["next"]}, headers=world.h(customer)).json()["signals"] == []
    assert [s["type"] for s in world.client.get(f"{memb}/signal", params={"after": 1}, headers=world.h(member)).json()["signals"]] == ["candidate"]
    # media flows (each browser reports ICE connected)
    assert world.client.post(f"{cust}/connected", headers=world.h(customer)).json()["state"] == "connected"
    assert world.client.post(f"{memb}/connected", headers=world.h(member)).json()["state"] == "connected"
    time.sleep(1.1)
    # the CUSTOMER hangs up: ended for both, signalling deleted, one system line with the duration
    ended = world.client.post(f"{cust}/end", headers=world.h(customer)).json()
    assert ended["state"] == "ended" and ended["ended_by"] == "customer" and ended["end_reason"] == "hung-up"
    assert world.client.get(f"{API}/shops/{shop}/sync", headers=world.h(member)).json()["calls"] == []
    assert world.sync(customer)["calls"] == []
    assert not [key for key in every_sf_key(world.redis) if key.startswith("sf:call:")]
    line = [x for x in world.read(customer, cid) if x["kind"] == "call"]
    assert len(line) == 1 and line[0]["body"].startswith("Voice call · 0 min 0") and line[0]["from"] == "system"
    # ending again is harmless; signalling a finished call is refused
    assert world.client.post(f"{memb}/end", headers=world.h(member)).json()["state"] == "ended"
    assert world.client.post(f"{cust}/signal", json={"type": "candidate", "payload": {}}, headers=world.h(customer)).status_code == 409


def test_ac_c12_6_the_member_can_end_it_too_and_only_the_two_parties_take_part(world):
    shop, member, customer, cid = _setup(world)
    colleague = world.user("Colleague")
    world.commerce.member(shop, colleague)
    k = _ring(world, customer, cid)["id"]
    world.client.post(f"{API}/shops/{shop}/calls/{k}/accept", headers=world.h(member))
    # first accept wins; a colleague cannot take over, listen to the signalling, or hang it up
    assert world.client.post(f"{API}/shops/{shop}/calls/{k}/accept", headers=world.h(colleague)).status_code == 409
    for method, tail, body in (("GET", "/signal", None), ("POST", "/signal", {"type": "offer", "payload": OFFER}),
                               ("POST", "/end", None), ("POST", "/connected", None)):
        r = world.client.request(method, f"{API}/shops/{shop}/calls/{k}{tail}", json=body, headers=world.h(colleague))
        assert r.status_code == 403 and r.json()["detail"]["code"] == "not-your-call", tail
    # the colleague's console does not list a call that is no longer ringing and is not theirs
    assert world.client.get(f"{API}/shops/{shop}/sync", headers=world.h(colleague)).json()["calls"] == []
    # a stranger cannot touch the customer's side
    stranger = world.user("Stranger")
    assert world.client.post(f"{API}/me/calls/{k}/end", headers=world.h(stranger)).status_code == 404
    assert world.client.get(f"{API}/me/calls/{k}/signal", headers=world.h(stranger)).status_code == 404
    world.client.post(f"{API}/me/calls/{k}/connected", headers=world.h(customer))
    ended = world.client.post(f"{API}/shops/{shop}/calls/{k}/end", headers=world.h(member)).json()
    assert ended["state"] == "ended" and ended["ended_by"] == "shop"
    assert world.sync(customer)["calls"] == []                                   # the customer's side is closed too
    assert world.db.get(m.Call, k).ended_at is not None


def test_ringing_times_out_declines_and_failures_are_clean(world, monkeypatch):
    shop, member, customer, cid = _setup(world)
    monkeypatch.setenv("SHOPFLOOR_LIMIT_CALL_CUSTOMER", "50/300")
    monkeypatch.setenv("SHOPFLOOR_CALL_RING_TIMEOUT_S", "5")
    k = _ring(world, customer, cid)["id"]
    # one live call at a time
    assert world.client.post(f"{API}/me/conversations/{cid}/calls", headers=world.h(customer)).json()["detail"]["code"] == "call-in-progress"
    time.sleep(5.2)
    # nobody answered: missed — for both sides, without any background job
    assert world.client.get(f"{API}/shops/{shop}/sync", headers=world.h(member)).json()["calls"] == []
    assert world.client.post(f"{API}/shops/{shop}/calls/{k}/accept", headers=world.h(member)).status_code == 409
    assert world.sync(customer)["calls"] == []
    row = world.db.get(m.Call, k)
    assert (row.state, row.ended_by, row.end_reason) == ("missed", "system", "no-answer")
    assert [x["body"] for x in world.read(customer, cid) if x["kind"] == "call"] == ["Missed voice call"]
    # declined
    k = _ring(world, customer, cid)["id"]
    assert world.client.post(f"{API}/shops/{shop}/calls/{k}/decline", headers=world.h(member)).json()["state"] == "declined"
    assert world.sync(customer)["calls"] == []
    # cancelled by the customer while ringing
    k = _ring(world, customer, cid)["id"]
    r = world.client.post(f"{API}/me/calls/{k}/end", headers=world.h(customer)).json()
    assert (r["state"], r["end_reason"]) == ("ended", "cancelled")
    # accepted but media never connects: failed after the connect timeout; or reported failed by a browser
    monkeypatch.setenv("SHOPFLOOR_CALL_CONNECT_TIMEOUT_S", "5")
    k = _ring(world, customer, cid)["id"]
    world.client.post(f"{API}/shops/{shop}/calls/{k}/accept", headers=world.h(member))
    world.client.post(f"{API}/me/calls/{k}/signal", json={"type": "offer", "payload": OFFER}, headers=world.h(customer))
    time.sleep(5.2)
    assert world.sync(customer)["calls"] == []
    assert world.db.get(m.Call, k).state == "failed" and world.db.get(m.Call, k).end_reason == "connect-timeout"
    assert not [key for key in every_sf_key(world.redis) if key.startswith("sf:call:")]     # signalling deleted
    k = _ring(world, customer, cid)["id"]
    world.client.post(f"{API}/shops/{shop}/calls/{k}/accept", headers=world.h(member))
    r = world.client.post(f"{API}/shops/{shop}/calls/{k}/failed", headers=world.h(member)).json()
    assert (r["state"], r["end_reason"]) == ("failed", "media-failed")
    # signalling abuse is bounded
    k = _ring(world, customer, cid)["id"]
    world.client.post(f"{API}/shops/{shop}/calls/{k}/accept", headers=world.h(member))
    huge = {"type": "offer", "payload": {"sdp": "x" * 20_000}}
    assert world.client.post(f"{API}/me/calls/{k}/signal", json=huge, headers=world.h(customer)).status_code == 413
    assert world.client.post(f"{API}/me/calls/{k}/signal", json={"type": "record", "payload": {}},
                             headers=world.h(customer)).status_code == 422


def test_od_37_interim_only_the_customer_starts_a_call(world):
    shop, member, customer, cid = _setup(world)
    r = world.client.post(f"{API}/shops/{shop}/conversations/{cid}/calls", headers=world.h(member))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "call-initiation-gated"
    assert world.db.query(m.Call).count() == 0
    # … and the table itself refuses a call that a customer did not start
    constraint = [c for c in m.Call.__table__.constraints if getattr(c, "name", "") == "ck_sf_call_customer_initiated"]
    assert constraint and "initiated_by = 'customer'" in str(constraint[0].sqltext)
    import pytest
    from sqlalchemy.exc import IntegrityError
    world.db.add(m.Call(conversation_id=cid, shop_id=shop, customer_user_id=str(customer.id), initiated_by="shop",
                        ring_expires_at=m.utcnow()))
    with pytest.raises(IntegrityError):
        world.db.commit()
    world.db.rollback()
    # a member without customers.call.answer cannot accept
    k = _ring(world, customer, cid)["id"]
    weak = world.user("Weak")
    world.commerce.member(shop, weak, "presence", "conversations", "reply")
    assert world.client.post(f"{API}/shops/{shop}/calls/{k}/accept", headers=world.h(weak)).status_code == 403


def test_ac_c12_6_no_recording_exists_and_no_path_could_make_one(world, tmp_path):
    shop, member, customer, cid = _setup(world)
    k = _ring(world, customer, cid)["id"]
    world.client.post(f"{API}/shops/{shop}/calls/{k}/accept", headers=world.h(member))
    world.client.post(f"{API}/me/calls/{k}/signal", json={"type": "offer", "payload": OFFER}, headers=world.h(customer))
    world.client.post(f"{API}/me/calls/{k}/connected", headers=world.h(customer))
    world.client.post(f"{API}/me/calls/{k}/end", headers=world.h(customer))
    # 1. the call table can hold no media: every column is an id, a state word, a name or a timestamp
    columns = {c["name"]: str(c["type"]).upper() for c in inspect(world.db.get_bind()).get_columns("sf_calls")}
    assert not any(t.startswith(("BLOB", "BYTEA", "LARGEBINARY", "TEXT", "JSON")) for t in columns.values()), columns
    assert not any(word in name for name in columns for word in ("sdp", "media", "audio", "record", "blob", "path", "url"))
    # 2. no attachment, no file and no Redis key came of the call
    assert world.db.query(m.Attachment).count() == 0
    assert not world.attachment_dir.exists() or not [p for p in world.attachment_dir.rglob("*") if p.is_file()]
    assert not [key for key in every_sf_key(world.redis) if key.startswith("sf:call:")]
    # 3. no route of the application records, uploads or serves call media: the call routes are the lifecycle and
    #    the signalling relay, and nothing else
    call_routes = sorted({path.split("/calls")[1] for _m, path, _d in api_routes(app) if "/shopfloor/" in path and "/calls" in path})
    assert call_routes == ["", "/{call_id}/accept", "/{call_id}/connected", "/{call_id}/decline", "/{call_id}/end",
                           "/{call_id}/failed", "/{call_id}/signal"]
    assert not [p for _m, p, _d in api_routes(app) if "record" in p.lower() and "shopfloor" in p]
    # 4. the signalling relay accepts session descriptions and candidates only — never a media payload type
    from PE.weespas.shopfloor import calls
    assert calls.SIGNAL_TYPES == ("offer", "answer", "candidate")
    # 5. the API says so to both sides
    assert world.client.get(f"{API}/ice-config", headers=world.h(customer)).json()["recording"] is False


def test_the_turn_boundary_mints_time_limited_credentials_and_defaults_to_no_external_server(world, monkeypatch):
    customer = world.user("C")
    doc = world.client.get(f"{API}/ice-config", headers=world.h(customer)).json()
    assert doc["ice_servers"] == [] and doc["relay_configured"] is False and "one machine" in doc["note"]
    monkeypatch.setenv("SHOPFLOOR_TURN_URLS", "turn:turn.example.internal:3478?transport=udp,turns:turn.example.internal:5349")
    monkeypatch.setenv("SHOPFLOOR_TURN_SECRET", "coturn-static-auth-secret")
    monkeypatch.setenv("SHOPFLOOR_ICE_SERVERS", '[{"urls": "stun:stun.example.internal:3478"}]')
    doc = world.client.get(f"{API}/ice-config", headers=world.h(customer)).json()
    assert doc["relay_configured"] is True and doc["ice_servers"][0] == {"urls": "stun:stun.example.internal:3478"}
    turn = doc["ice_servers"][1]
    expiry, uid = turn["username"].split(":")
    assert uid == str(customer.id) and 0 < int(expiry) - time.time() <= 601
    import base64, hashlib, hmac
    assert turn["credential"] == base64.b64encode(hmac.new(b"coturn-static-auth-secret", turn["username"].encode(),
                                                           hashlib.sha1).digest()).decode()
    assert "coturn-static-auth-secret" not in str(doc)                          # the secret never leaves the server
